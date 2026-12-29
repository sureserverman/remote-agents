"""A preset set on an agent's server is there before the pane, or there is no pane."""

from __future__ import annotations

import pytest

from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import AgentServerAddress, ServerHold
from remote_agents.ports.terminal import SERVER_UNAVAILABLE

OPENCODE, PROJECT = ProfileId("opencode"), ProjectId("p" * 24)
ADDRESS = AgentServerAddress("http://127.0.0.1:1", "secret")


class Rig:
    def __init__(self, tmp_path, answer, *, served=True) -> None:
        self.steps: list[object] = []
        self.creates: list[bool] = []
        self.answer = answer
        self.folder = tmp_path
        self.intent_directory = tmp_path / "intents"
        profile = LaunchProfile("/fixture/opencode", ("/fixture/opencode",), {}, None)
        self.terminal = TmuxTerminal(
            self,
            {PROJECT: tmp_path},
            {},
            startup_timeout=0.01,
            profile_factories={OPENCODE: lambda *_: profile},
            resume_profile_factories={OPENCODE: lambda *_: profile},
            servers={"opencode": self} if served else {},
            server_permissions={OPENCODE: self},
        )

    # the gateway
    async def inventory(self):
        return TmuxInventory((), ())

    async def capture(self, *_args, **_kwargs):
        return ""

    async def launch(self, *_args):
        self.steps.append("pane")

    # the servers
    async def ensure(self, *_args, live=None):
        self.steps.append("server")
        return ADDRESS

    async def conversation(self, _session_id):
        return "ses_a"

    async def stop(self, _session_id, *, failed_launch=False):
        self.steps.append(("stop", failed_launch))

    # the permissions
    async def set(self, address, conversation, folder, preset, *, create=False):
        assert (address, conversation, folder) == (ADDRESS, "ses_a", self.folder)
        self.creates.append(create)
        self.steps.append(preset)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def start(self, how, preset):
        session = SessionId.new()
        if how == "launch":
            return await self.terminal.launch(session, PROJECT, OPENCODE, permissions=preset)
        source = ProviderConversationId("ses_a")
        return await self.terminal.resume(session, PROJECT, OPENCODE, source, permissions=preset)


@pytest.mark.parametrize("how", ["launch", "resume"])
@pytest.mark.parametrize("preset", [PermissionPreset.ASK, PermissionPreset.PROVIDER_DEFAULT])
async def test_the_preset_is_on_the_server_before_the_pane_opens(tmp_path, how, preset) -> None:
    rig = Rig(tmp_path, True)
    await rig.start(how, preset)
    assert rig.steps[:3] == ["server", preset, "pane"]


@pytest.mark.parametrize("how", ["launch", "resume"])
@pytest.mark.parametrize("answer", [False, RuntimeError("server went away")])
async def test_a_preset_the_server_did_not_take_opens_no_pane(tmp_path, how, answer) -> None:
    rig = Rig(tmp_path, answer)
    seen = await rig.start(how, PermissionPreset.ASK)
    assert (seen.detail, seen.server_hold) == (SERVER_UNAVAILABLE, ServerHold.PERMISSIONS)
    assert "pane" not in rig.steps


async def test_an_agent_with_no_server_starts_only_with_its_own_configuration(tmp_path) -> None:
    rig = Rig(tmp_path, True, served=False)
    refused = await rig.start("launch", PermissionPreset.FULL_ACCESS)
    assert refused.server_hold is ServerHold.PERMISSIONS and rig.steps == []
    await rig.start("launch", PermissionPreset.PROVIDER_DEFAULT)
    assert rig.steps == ["pane"]


async def test_only_a_launch_that_owes_a_default_model_creates_the_conversation(tmp_path) -> None:
    """The model route needs a conversation, and the agent creates one only at its first prompt."""
    rig = Rig(tmp_path, True)
    preset = PermissionPreset.PROVIDER_DEFAULT
    for owed in ({}, {"model": "proof/second"}, {"effort": "high"}):
        await rig.terminal.launch(SessionId.new(), PROJECT, OPENCODE, permissions=preset, **owed)
    await rig.start("resume", preset)
    assert rig.creates == [False, True, True, False]
