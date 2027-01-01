"""The real Pi on the stand-in model, driven by the terminal the service uses.

It costs nothing and reads no login: the model answers on 127.0.0.1, Pi runs offline, and its
folder is `.pi/agent` under a throwaway home. The tmux server is private and is ended here.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from owned_sockets import owned_socket
from pi_stand_in import StandInModel, pi_agent_folder, stand_in_model

from remote_agents.adapters.agents.registry import (
    default_settings_path,
    install_agent_hooks,
    message_inboxes,
    profile_composers,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.adapters.tmux.composer import PaneState, classify
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.domain.conversations import ProviderConversationId, ResolvedConversation
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend, UsageQuery

PI = ProfileId("pi")
PROJECT = ProjectId("stand-in")


class Drill:
    def __init__(self, root: Path, model: StandInModel, executable: Path) -> None:
        self.model = model
        self.home = root / "home"
        self.home.mkdir()
        pi_agent_folder(self.home / ".pi" / "agent", model.address)
        self.project = root / "project"
        self.project.mkdir()
        self._executable = executable
        self._definition = next(p for p in closed_profiles() if p.profile_id == PI)
        self.spool = root / "activity"
        built = provider_descriptors(pi_home=self.home, activity_directory=self.spool)
        (self._pi,) = [d for d in built if d.profile_id == PI]
        self.markers = FileTurnMarkers(self.spool)
        self.socket = owned_socket("pi")
        self.gateway = TmuxGateway(
            self.socket, AsyncTmuxRunner(), intent_directory=root / "intents"
        )
        self.terminal = TmuxTerminal(
            self.gateway,
            {PROJECT: self.project},
            {},
            profile_factories={PI: self._launch},
            resume_profile_factories={PI: self._resume},
            startup_timeout=20,
            trust_dialogs=profile_trust_dialogs(),
            composers=profile_composers(),
            turn_markers=self.markers,
            message_inboxes=message_inboxes(self.spool),
        )

    def _environment(self) -> dict[str, str]:
        kept = {key: os.environ[key] for key in ("LANG", "PATH", "TERM") if key in os.environ}
        return kept | {"HOME": str(self.home), "PI_OFFLINE": "1"}

    def _launch(self, session_id: SessionId, *_: object):
        return build_launch_profile(
            self._definition, self._executable, session_id, self._environment()
        )

    def _resume(self, session_id: SessionId, source: ProviderConversationId, *_: object):
        return build_resume_profile(
            self._definition, self._executable, session_id, source, self._environment()
        )

    async def history(self) -> list[ResolvedConversation]:
        assert self._pi.sessions is not None
        listed = self._pi.sessions({PROJECT: self.project}, None)
        page = await listed.list_conversations(
            profile_id=PI, project_id=PROJECT, page=1, page_size=10
        )
        found = [await listed.resolve_conversation(row.reference) for row in page.conversations]
        return [conversation for conversation in found if conversation is not None]

    def reported_context(self, session_id: SessionId) -> ContextWindow | None:
        """How full the conversation is as Pi's extension left it, and not as the pane shows it."""
        return self._reported(session_id).context

    def reported_spend(self, session_id: SessionId) -> SessionSpend | None:
        """What the conversation used, as Pi's extension left it."""
        return self._reported(session_id).spend

    def _reported(self, session_id: SessionId) -> AgentUsage:
        query = UsageQuery(PI, self.project, datetime.now(UTC), session_id=str(session_id))
        return self._pi.usage.read(query)  # type: ignore[union-attr,return-value]

    async def screen(self, session_id: SessionId, shows: Callable[[str], bool]) -> str:
        """The pane once it is idle and `shows` it, within twenty seconds."""
        shown = ""
        for _ in range(200):
            shown = await self.gateway.capture(session_id, styled=True)
            if classify(shown, self._pi) is PaneState.IDLE and shows(shown):
                return shown
            await asyncio.sleep(0.1)
        raise AssertionError(f"Pi never showed it:\n{shown}")

    def report(self, executable: Path | None = None) -> None:
        """Install Pi's reporting as the owner does, into this home and this spool."""
        self.spool.mkdir(mode=0o700)
        path = default_settings_path(self.home, provider="pi", environment={})
        installed = install_agent_hooks(
            path, provider="pi", activity_directory=self.spool, executable=executable
        )
        assert installed.changed and path.is_relative_to(self.home)

    async def resize(self, session_id: SessionId, columns: int) -> None:
        window = f"=ra-{session_id}:"
        await AsyncTmuxRunner().run(
            "tmux", "-L", self.socket, "resize-window", "-t", window, "-x", str(columns)
        )

    def keep_little_when_compacting(self) -> None:
        """Let a conversation of a few turns be compacted: Pi keeps the last 20k tokens."""
        path = self.home / ".pi" / "agent" / "settings.json"
        settings = json.loads(path.read_text()) | {"compaction": {"keepRecentTokens": 1}}
        path.write_text(json.dumps(settings))

    def ask_about_trust(self) -> None:
        (self.project / ".pi").mkdir()
        (self.project / ".pi" / "settings.json").write_text("{}")


@asynccontextmanager
async def pi_drill(root: Path) -> AsyncIterator[Drill]:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    pi = shutil.which("pi")
    if pi is None or shutil.which("tmux") is None:
        pytest.skip("BLOCKED: pi or tmux is not installed")
    with stand_in_model() as model:
        drill = Drill(root, model, Path(pi))
        try:
            yield drill
        finally:
            for pane in (await drill.gateway.inventory()).managed:
                await drill.gateway.destroy(pane.session_id)
