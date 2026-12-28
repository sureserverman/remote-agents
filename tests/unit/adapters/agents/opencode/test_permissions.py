"""The presets as OpenCode session rules, against a server that answers as 2.6.4 was measured to."""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.permissions import RULES, OpenCodeSessionRules
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import AgentServerAddress

ADDRESS = AgentServerAddress("http://127.0.0.1:1", "secret")
FOLDER = Path("/work/project")
ASK, FULL = PermissionPreset.ASK, PermissionPreset.FULL_ACCESS
DEFAULT = PermissionPreset.PROVIDER_DEFAULT


class Server:
    """`POST` answers an existing session unchanged, `null` in a `PATCH` changes nothing."""

    def __init__(self, **held) -> None:
        self.sessions = {
            key: {"id": key} | ({} if rules is None else {"permissions": rules})
            for key, rules in held.items()
        }
        self.calls: list[tuple[str, str]] = []
        self.deaf = False
        self.status = None

    async def call(self, method, path, body):
        self.calls.append((method, path))
        if self.status is not None:
            return self.status, None
        name = path.rsplit("/", 1)[-1]
        if method == "POST":
            row = {"id": body["id"], "location": body["location"]}
            if not self.deaf:
                row["permissions"] = body["permissions"]
            return 200, {"data": self.sessions.setdefault(body["id"], row)}
        if name not in self.sessions:
            return 404, "not found"
        if method == "PATCH":
            if body["permissions"] is not None and not self.deaf:
                self.sessions[name]["permissions"] = body["permissions"]
            return 204, None
        return 200, {"data": self.sessions[name]}

    async def set(self, preset, conversation="ses_a"):
        rules = OpenCodeSessionRules(lambda address: OpenCodeApi(address, call=self.call))
        return await rules.set(ADDRESS, conversation, FOLDER, preset)

    def rules(self, conversation="ses_a"):
        return self.sessions[conversation].get("permissions")


@pytest.mark.parametrize("preset", [ASK, FULL])
async def test_a_new_session_is_created_with_its_rules_in_its_folder(preset) -> None:
    server = Server()
    assert await server.set(preset)
    assert server.rules() == RULES[preset]
    assert server.sessions["ses_a"]["location"] == {"directory": str(FOLDER)}


@pytest.mark.parametrize("held", [None, [], RULES[FULL], [{"action": "x"}]])
async def test_a_resumed_session_changes_to_the_chosen_rules(held) -> None:
    server = Server(ses_a=held)
    assert await server.set(ASK)
    assert server.rules() == RULES[ASK]


async def test_the_agents_own_configuration_takes_away_an_earlier_full_access() -> None:
    """A conversation started under `Full access` must not keep it under another choice."""
    server = Server(ses_a=RULES[FULL])
    assert await server.set(DEFAULT)
    assert server.rules() == []


async def test_the_agents_own_configuration_leaves_other_rules_and_new_sessions_alone() -> None:
    theirs = [{"action": "shell", "resource": "rm *", "effect": "deny"}]
    server = Server(ses_a=theirs)
    assert await server.set(DEFAULT) and await server.set(DEFAULT, "ses_new")
    assert server.rules() == theirs and "ses_new" not in server.sessions
    assert {method for method, _ in server.calls} == {"GET"}


@pytest.mark.parametrize("held", [{}, {"ses_a": RULES[FULL]}])
async def test_a_server_that_does_not_keep_the_rules_is_not_believed(held) -> None:
    server = Server(**held)
    server.deaf = True
    assert not await server.set(ASK)


@pytest.mark.parametrize("status", [0, 401, 500])
@pytest.mark.parametrize("preset", [ASK, FULL, DEFAULT])
async def test_an_unreadable_server_holds_the_launch(status, preset) -> None:
    server = Server(ses_a=None)
    server.status = status
    assert not await server.set(preset)


async def test_rules_that_cannot_be_read_are_not_none() -> None:
    assert not await Server(ses_a="odd").set(DEFAULT)


async def test_approve_for_me_is_neither_declared_nor_taken() -> None:
    declared = descriptor()
    assert PermissionPreset.APPROVE_FOR_ME not in declared.permission_presets
    server = Server()
    assert not await server.set(PermissionPreset.APPROVE_FOR_ME)
    assert server.calls == []


def test_ask_me_only_ever_asks_and_full_access_only_ever_allows() -> None:
    """An `allow` under "Ask me" would undo a denial of the owner's: the last match wins."""
    assert {rule["effect"] for rule in RULES[ASK]} == {"ask"}
    assert RULES[FULL] == [{"action": "*", "resource": "*", "effect": "allow"}]
