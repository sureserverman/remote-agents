"""The presets as OpenCode session rules, against a server that answers as 2.6.4 was measured to."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from held_modes import HeldModes

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.permissions import (
    RULES,
    OpenCodeLivePermissions,
    OpenCodeSessionRules,
)
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.live_permissions import LivePermissionsContext

ADDRESS = AgentServerAddress("http://127.0.0.1:1", "secret")
FOLDER = Path("/work/project")
ASK, FULL = PermissionPreset.ASK, PermissionPreset.FULL_ACCESS
DEFAULT = PermissionPreset.PROVIDER_DEFAULT
LIVE_SESSION = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e01"))
OPENCODE = ProfileId("opencode")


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
        self.patch_status: int | None = None
        self.create_status: int | None = None

    async def call(self, method, path, body):
        self.calls.append((method, path))
        if self.status is not None:
            return self.status, None
        name = path.rsplit("/", 1)[-1]
        if method == "POST":
            row = {"id": body["id"], "location": body["location"]}
            if self.create_status is not None:
                return self.create_status, None
            if not self.deaf and "permissions" in body:
                row["permissions"] = body["permissions"]
            return 200, {"data": self.sessions.setdefault(body["id"], row)}
        if name not in self.sessions:
            return 404, "not found"
        if method == "PATCH":
            if self.patch_status is not None:
                return self.patch_status, None
            if body["permissions"] is not None and not self.deaf:
                self.sessions[name]["permissions"] = body["permissions"]
            return 204, None
        return 200, {"data": self.sessions[name]}

    async def set(self, preset, conversation="ses_a", *, create=False):
        rules = OpenCodeSessionRules(lambda address: OpenCodeApi(address, call=self.call))
        return await rules.set(ADDRESS, conversation, FOLDER, preset, create=create)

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


async def test_a_launch_that_owes_a_model_creates_the_conversation_with_no_rules() -> None:
    server = Server()
    assert await server.set(DEFAULT, create=True)
    assert server.sessions["ses_a"] == {"id": "ses_a", "location": {"directory": str(FOLDER)}}


async def test_a_conversation_that_exists_is_not_created_again_and_loses_an_earlier_preset() -> (
    None
):
    server = Server(ses_a=RULES[FULL])
    assert await server.set(DEFAULT, create=True)
    assert server.rules() == [] and "POST" not in {method for method, _ in server.calls}


async def test_a_refused_create_does_not_hold_a_launch_on_the_agents_own_configuration() -> None:
    server = Server()
    server.create_status = 500
    assert await server.set(DEFAULT, create=True)
    assert server.sessions == {}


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


class _Servers:
    """One running session's server record, as the server port reports it."""

    def __init__(self, address=ADDRESS, conversation="ses_live_a") -> None:
        self.address_of = address
        self.conversation_of = conversation
        self.seen: list[tuple[str, SessionId]] = []

    async def address(self, session_id):
        self.seen.append(("address", session_id))
        return self.address_of

    async def conversation(self, session_id):
        self.seen.append(("conversation", session_id))
        return self.conversation_of


def _context(servers=None):
    return LivePermissionsContext(
        activity_directory=Path("/nonexistent/opencode-live-permissions-activity"),
        pane=None,
        present_conversation=None,
        mode_changes=HeldModes(),
        servers={} if servers is None else {OPENCODE: servers},
    )


def _live(server, *, servers=None):
    running = _Servers() if servers is None else servers
    return OpenCodeLivePermissions(
        _context(running),
        api_factory=lambda address: OpenCodeApi(address, call=server.call),
    )


def test_opencode_declares_ask_and_full_access_live_and_never_approve_for_me() -> None:
    declared = descriptor()
    assert declared.live_permissions is not None
    live = declared.live_permissions(_context())
    assert tuple(live.choices) == (ASK, FULL)
    assert PermissionPreset.APPROVE_FOR_ME not in live.choices


def test_the_shared_choice_reader_lists_the_two_declared_choices() -> None:
    declared = descriptor()
    live = declared.live_permissions(_context())
    settings = PermissionSettings(
        object(),
        profiles={OPENCODE: declared.permission_presets},
        names={OPENCODE: declared.name},
        live_permissions={OPENCODE: live},
    )
    choices = settings.live_choices(OPENCODE)
    assert [choice.value for choice in choices] == [ASK, FULL]
    assert [choice.label for choice in choices] == ["Ask me", "Full access"]


@pytest.mark.parametrize(("held", "chosen"), [(FULL, ASK), (ASK, FULL)])
async def test_the_live_applier_sets_the_rules_once_and_skips_an_unchanged_choice(
    held, chosen
) -> None:
    server = Server(ses_live_a=RULES[held])
    running = _Servers()
    live = _live(server, servers=running)

    first = await live.apply(LIVE_SESSION, chosen)

    assert first.changed and first.reason is None
    assert server.rules("ses_live_a") == RULES[chosen]
    assert [method for method, _ in server.calls].count("PATCH") == 1
    assert running.seen == [("address", LIVE_SESSION), ("conversation", LIVE_SESSION)]

    server.calls.clear()
    second = await live.apply(LIVE_SESSION, chosen)

    assert second.changed and second.reason is None
    assert server.rules("ses_live_a") == RULES[chosen]
    assert [method for method, _ in server.calls] == ["GET"]


async def test_approve_for_me_and_the_agents_own_configuration_are_not_live_choices() -> None:
    server = Server()
    live = _live(server)
    for preset in (PermissionPreset.APPROVE_FOR_ME, DEFAULT):
        outcome = await live.apply(LIVE_SESSION, preset)
        assert not outcome.changed
        assert "not a live OpenCode choice" in outcome.reason
    assert server.calls == []


@pytest.mark.parametrize(("status", "retryable"), [(0, True), (404, True), (500, True)])
async def test_a_state_whose_rules_cannot_be_read_is_refused_with_its_reason(
    status, retryable
) -> None:
    server = Server(ses_live_a=RULES[ASK])
    server.status = status
    outcome = await _live(server).apply(LIVE_SESSION, FULL)
    assert not outcome.changed and outcome.retryable is retryable
    assert "could not be read" in outcome.reason and str(status) in outcome.reason


async def test_a_refused_patch_is_returned_with_its_reason() -> None:
    server = Server(ses_live_a=RULES[ASK])
    server.patch_status = 400
    outcome = await _live(server).apply(LIVE_SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert outcome.reason == "the session rules were refused (status 400)"


async def test_a_live_server_that_does_not_keep_the_rules_is_not_believed() -> None:
    server = Server(ses_live_a=RULES[ASK])
    server.deaf = True
    outcome = await _live(server).apply(LIVE_SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert outcome.reason == "the session rules were not taken"


async def test_a_lost_read_back_after_a_taken_patch_is_retryable() -> None:
    server = Server(ses_live_a=RULES[ASK])
    calls = {"patch": 0, "after": 0}

    async def call(method, path, body):
        if method == "PATCH":
            calls["patch"] += 1
        elif calls["patch"]:
            calls["after"] += 1
            if calls["after"] == 1:
                return 500, None
        return await server.call(method, path, body)

    live = OpenCodeLivePermissions(
        _context(_Servers()),
        api_factory=lambda address: OpenCodeApi(address, call=call),
    )
    first = await live.apply(LIVE_SESSION, FULL)
    assert not first.changed and first.retryable
    second = await live.apply(LIVE_SESSION, FULL)
    assert second.changed and calls["patch"] == 1


async def test_a_session_with_no_server_or_no_address_is_refused_with_its_reason() -> None:
    server = Server(ses_live_a=RULES[ASK])
    no_server = OpenCodeLivePermissions(
        _context(None), api_factory=lambda address: OpenCodeApi(address, call=server.call)
    )
    missing = await no_server.apply(LIVE_SESSION, FULL)
    assert not missing.changed and not missing.retryable and "not available" in missing.reason

    no_address = await _live(server, servers=_Servers(address=None)).apply(LIVE_SESSION, FULL)
    assert not no_address.changed and no_address.retryable and "not running" in no_address.reason
    assert server.calls == []


async def test_what_a_session_shows_is_read_off_its_server_and_changes_nothing() -> None:
    server = Server(ses_live_a=RULES[ASK])
    live = _live(server)
    assert await live.shows(LIVE_SESSION, ASK) is True
    assert await live.shows(LIVE_SESSION, FULL) is False
    assert {method for method, _ in server.calls} == {"GET"}
    server.status = 500
    assert await live.shows(LIVE_SESSION, ASK) is None
    assert await _live(server, servers=_Servers(address=None)).shows(LIVE_SESSION, ASK) is None
