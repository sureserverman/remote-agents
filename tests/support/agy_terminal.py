"""The real Antigravity on the owner's login, driven by the terminal the service uses.

Its turns are the owner's quota, so a drill sends short one-line prompts and few of them. It works
in a new folder, on a private tmux server that is ended here, and gives the owner's settings back
(`agy_drill`). The conversations stay in the owner's history.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from agy_drill import QuotaLow, quota_left, restored_settings, settings_unchanged
from owned_sockets import owned_socket

from remote_agents.adapters.agents.registry import (
    connected_resumes,
    install_agent_hooks,
    launch_permissions,
    profile_composers,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.tmux.composer import PaneState, classify
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.composition.tui import _curated_environment
from remote_agents.domain.conversations import ProviderConversationId, ResolvedConversation
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset, closed_profiles

AGY = ProfileId("agy")
#: The launch's own settings, and those of an owner who wants no questions beside them. Antigravity
#: takes the last `--settings` alone, so a choice at launch has to bring its own.
SETTINGS = '{"usageIndicators":["context"]}'
LOOSE = (
    '{"usageIndicators":["context"],"agentMode":"accept-edits","toolPermission":"always-proceed"}'
)
PROJECT = ProjectId("drill")


class Drill:
    def __init__(self, root: Path, executable: Path) -> None:
        self.project = root / "project"
        self.project.mkdir()
        self.spool = root / "activity"
        self.markers = FileTurnMarkers(self.spool)
        self.settings = SETTINGS
        self._executable = executable
        self._definition = next(p for p in closed_profiles() if p.profile_id == AGY)
        (self._agy,) = [d for d in provider_descriptors() if d.profile_id == AGY]
        self._environment = _curated_environment(os.environ)
        self.gateway = TmuxGateway(
            owned_socket("agy"), AsyncTmuxRunner(), intent_directory=root / "intents"
        )
        self.terminal = TmuxTerminal(
            self.gateway,
            {PROJECT: self.project},
            {},
            profile_factories={AGY: self._launch},
            resume_profile_factories={AGY: self._resume},
            startup_timeout=20,
            trust_dialogs=profile_trust_dialogs(),
            composers=profile_composers(),
            turn_markers=self.markers,
            launch_permissions=launch_permissions(),
            connected_resumes=connected_resumes(),
        )

    def _launch(self, session_id: SessionId, remote_control: bool, *_: object):
        profile = build_launch_profile(
            self._definition,
            self._executable,
            session_id,
            self._environment,
            remote_control=remote_control,
        )
        assert profile.argv.count(SETTINGS) == 1
        said = tuple(self.settings if word == SETTINGS else word for word in profile.argv)
        return replace(profile, argv=said)

    def _resume(self, session_id: SessionId, source: ProviderConversationId, *_: object):
        return build_resume_profile(
            self._definition, self._executable, session_id, source, self._environment
        )

    def report(self, executable: Path | None = None) -> None:
        """Install our entry as the owner does, but in this folder's own hook file: the owner's
        is read by every session on the host. Antigravity reads it again at each turn."""
        self.spool.mkdir(mode=0o700, exist_ok=True)
        path = self.project / ".agents" / "hooks.json"
        path.parent.mkdir(exist_ok=True)
        installed = install_agent_hooks(
            path, provider="agy", activity_directory=self.spool, executable=executable
        )
        assert installed.changed

    async def open(self, permissions: PermissionPreset | None = None) -> SessionId:
        """A new session, its folder trusted, at its empty box."""
        session_id = SessionId.new()
        launched = await self.terminal.launch(session_id, PROJECT, AGY, permissions=permissions)
        assert launched.live or launched.awaiting_trust, launched.detail
        if launched.awaiting_trust:
            assert (await self.terminal.answer_trust(session_id)).pressed
        await self.screen(session_id, lambda _: True)
        return session_id

    async def type(self, session_id: SessionId, words: str) -> None:
        """What the owner types into the pane, past the service, which so learns nothing of it."""
        for letter in words:
            key = {" ": "Space"}.get(letter, letter)
            await self.gateway.send_keys(session_id, (key,))
        await asyncio.sleep(0.5)
        await self.gateway.send_keys(session_id, ("Enter",))

    async def history(self) -> list[ResolvedConversation]:
        assert self._agy.sessions is not None
        listed = self._agy.sessions({PROJECT: self.project}, None)
        page = await listed.list_conversations(
            profile_id=AGY, project_id=PROJECT, page=1, page_size=10
        )
        assert page.unavailable_reason is None
        found = [await listed.resolve_conversation(row.reference) for row in page.conversations]
        return [conversation for conversation in found if conversation is not None]

    async def screen(self, session_id: SessionId, shows: Callable[[str], bool]) -> str:
        """The pane once it is idle and `shows` it, within a minute."""
        shown = ""
        for _ in range(300):
            shown = await self.gateway.capture(session_id, styled=True)
            if classify(shown, self._agy) is PaneState.IDLE and shows(shown):
                return shown
            await asyncio.sleep(0.2)
        raise AssertionError(f"Antigravity never showed it:\n{shown}")


@asynccontextmanager
async def agy_drill(root: Path) -> AsyncIterator[Drill]:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    agy = shutil.which("agy")
    if agy is None or shutil.which("tmux") is None:
        pytest.skip("BLOCKED: agy or tmux is not installed")
    try:
        quota_left()
    except QuotaLow as low:
        pytest.skip(f"BLOCKED: {low}")
    with restored_settings(root):
        drill = Drill(root, Path(agy))
        try:
            yield drill
        finally:
            for pane in (await drill.gateway.inventory()).managed:
                await drill.gateway.destroy(pane.session_id)
    assert settings_unchanged(), "the owner's settings are not what they were"
