"""Opt-in: a whole session of the real Pi, driven by the terminal the service uses.

It costs nothing and reads no login: the model is a stand-in on 127.0.0.1, Pi runs offline, and
its folder is `.pi/agent` under a throwaway home. The tmux server is private and is ended here.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from owned_sockets import owned_socket
from pi_stand_in import ANSWER, TAKE_YOUR_TIME, StandInModel, pi_agent_folder, stand_in_model

from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.tmux.composer import PaneState, classify
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.domain.conversations import ProviderConversationId, ResolvedConversation
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import PromptOutcome, PromptReason

pytestmark = pytest.mark.live_acceptance

PI = ProfileId("pi")
PROJECT = ProjectId("stand-in")
TWO_LINES = "hello from the relay\nand its second line"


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
        (self._pi,) = [d for d in provider_descriptors(pi_home=self.home) if d.profile_id == PI]
        self.gateway = TmuxGateway(
            owned_socket("pi"), AsyncTmuxRunner(), intent_directory=root / "intents"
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

    async def screen(self, session_id: SessionId, shows: Callable[[str], bool]) -> str:
        """The pane once it is idle and `shows` it, within twenty seconds."""
        shown = ""
        for _ in range(200):
            shown = await self.gateway.capture(session_id, styled=True)
            if classify(shown, self._pi) is PaneState.IDLE and shows(shown):
                return shown
            await asyncio.sleep(0.1)
        raise AssertionError(f"Pi never showed it:\n{shown}")

    def ask_about_trust(self) -> None:
        (self.project / ".pi").mkdir()
        (self.project / ".pi" / "settings.json").write_text("{}")


@asynccontextmanager
async def _drill(root: Path) -> AsyncIterator[Drill]:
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


async def test_a_session_is_launched_told_stopped_listed_and_resumed(tmp_path: Path) -> None:
    async with _drill(tmp_path) as drill:
        first = SessionId.new()
        launched = await drill.terminal.launch(first, PROJECT, PI)
        assert launched.live and not launched.awaiting_trust, launched.detail
        await drill.screen(first, lambda _: True)
        assert await drill.history() == []

        sent = await drill.terminal.send_prompt(first, TWO_LINES)
        assert sent.outcome is PromptOutcome.SENT, sent
        await drill.screen(first, lambda shown: ANSWER in shown)
        assert drill.model.prompts == [TWO_LINES]

        await drill.terminal.send_prompt(first, "/name the stand-in session")
        await drill.screen(first, lambda shown: "the stand-in session" in shown)
        assert drill.model.prompts == [TWO_LINES], "the command went to the model"

        stopped = await drill.terminal.graceful_stop(first, PI)
        assert stopped.preserved, stopped.detail
        await drill.terminal.cleanup(first)

        (kept,) = await drill.history()
        assert kept.summary.description == "the stand-in session"

        second = SessionId.new()
        resumed = await drill.terminal.resume(second, PROJECT, PI, kept.provider_conversation_id)
        assert resumed.live and not resumed.awaiting_trust, resumed.detail
        await drill.screen(second, lambda shown: ANSWER in shown)
        assert drill.model.prompts == [TWO_LINES], "a resume asked the model something"


async def test_a_message_sent_into_a_running_turn_is_refused_and_not_typed(tmp_path: Path) -> None:
    async with _drill(tmp_path) as drill:
        session_id = SessionId.new()
        await drill.terminal.launch(session_id, PROJECT, PI)
        await drill.screen(session_id, lambda _: True)
        await drill.terminal.send_prompt(session_id, TAKE_YOUR_TIME)

        for _ in range(5):
            sent = await drill.terminal.send_prompt(session_id, "typed too early")
            assert (sent.outcome, sent.reason) == (PromptOutcome.REFUSED, PromptReason.BUSY)
            assert "typed too early" not in await drill.gateway.capture(session_id)
            await asyncio.sleep(1)

        await drill.screen(session_id, lambda shown: ANSWER in shown)
        assert (await drill.terminal.send_prompt(session_id, "now")).outcome is PromptOutcome.SENT
        await drill.screen(session_id, lambda shown: shown.count(ANSWER) == 2)
        assert drill.model.prompts == [TAKE_YOUR_TIME, "now"]


async def test_the_trust_question_is_seen_and_answered_from_outside(tmp_path: Path) -> None:
    async with _drill(tmp_path) as drill:
        drill.ask_about_trust()
        session_id = SessionId.new()

        launched = await drill.terminal.launch(session_id, PROJECT, PI)
        assert launched.awaiting_trust
        answer = await drill.terminal.answer_trust(session_id)

        assert answer.pressed and answer.observed is not TrustState.AWAITING
        await drill.screen(session_id, lambda _: True)
        saved = (drill.home / ".pi" / "agent" / "trust.json").read_text()
        assert str(drill.project.resolve()) in saved and "true" in saved


async def test_a_resume_that_meets_the_question_says_so_and_a_no_ends_it(tmp_path: Path) -> None:
    async with _drill(tmp_path) as drill:
        first = SessionId.new()
        await drill.terminal.launch(first, PROJECT, PI)
        await drill.screen(first, lambda _: True)
        await drill.terminal.send_prompt(first, "hello")
        await drill.screen(first, lambda shown: ANSWER in shown)
        await drill.terminal.graceful_stop(first, PI)
        await drill.terminal.cleanup(first)
        (kept,) = await drill.history()
        drill.ask_about_trust()

        second = SessionId.new()
        resumed = await drill.terminal.resume(second, PROJECT, PI, kept.provider_conversation_id)
        assert resumed.awaiting_trust, "the question came later than the resume waited for it"
        declined = await drill.terminal.decline_trust(second)

        assert not declined.live
        assert await drill.terminal.inspect(second) is None
        assert not (drill.home / ".pi" / "agent" / "trust.json").exists()
