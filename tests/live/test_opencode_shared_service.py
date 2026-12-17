"""OpenCode 2's shared service can host managed sessions, measured on the installed CLI.

Each drill runs in private network and process namespaces with a throwaway home and a loopback
model (`tests/support/opencode_shared.py`). It proves the local protocol only: nothing here
says anything about a phone, the internet or a paid account.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from opencode_shared import (
    VERSION,
    LabFailure,
    SharedServiceLab,
    run_isolated,
    unavailable,
    wait_until,
)

from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.opencode.shared import SharedOpenCodeServers
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tmux.runtime import LaunchProfile
from remote_agents.application.activity import drain_activity
from remote_agents.application.commands import LaunchCommand
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import closed_profiles, opencode_session_id
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.production import ProductionPaths

pytestmark = pytest.mark.live_acceptance

#: What a pane launched the private-server way carries, and what a service it starts inherits.
_IDENTITY = {
    "REMOTE_AGENTS_SESSION_ID": "drill-session",
    "REMOTE_AGENTS_OPENCODE_SESSION": "ses_drill",
}


def _measured(scenario: str, folder: Path) -> dict[str, Any]:
    reason = unavailable()
    if reason is not None:
        pytest.skip(reason)
    return run_isolated(Path(__file__).resolve(), scenario, folder, timeout=180)


def test_two_sessions_in_one_folder_are_answered_from_either_client(tmp_path: Path) -> None:
    facts = _measured("control", tmp_path)

    assert facts["clean_start_identity_names"] == []
    assert facts["requests_distinct"]
    assert facts["paired_reply_status"] == 204
    assert facts["paired_continued_in_its_pane"]
    assert facts["other_request_untouched"]
    assert facts["control_refuses_the_other_sessions_request"]
    assert facts["control_answered"]
    assert facts["control_continued_in_its_pane"]
    assert facts["continuations"] == {"MARKER_A": 1, "MARKER_B": 1}
    assert facts["panes_show_only_their_own_turn"]
    assert facts["one_service_process"]
    assert facts["receipt_refuses_a_credential"]


def test_a_pane_restarts_a_stopped_service_with_the_panes_own_environment(tmp_path: Path) -> None:
    facts = _measured("restart", tmp_path)

    assert facts["restarted_by_a_pane_with_identity"] == sorted(_IDENTITY)
    assert facts["restarted_by_a_pane_without_identity"] == []


def test_each_managed_turn_is_reported_once_and_a_turn_by_hand_is_not(tmp_path: Path) -> None:
    """The composed runtime, two managed sessions and one opened by hand, in one folder."""
    facts = _measured("managed", tmp_path)

    once = {"completed": 1, "needs_answer": 1}
    assert facts["on_the_shared_service"] == {"a": True, "b": True}
    assert facts["service_identity_names"] == []
    assert facts["notices"] == {"a": once, "b": once}
    assert facts["reported_by_the_replaced_plugin"] == 0
    # The plugin was then replaced under the running service, which was not restarted.
    assert facts["notices_after_the_update"] == {"a": once, "b": once}
    assert facts["reported_by_the_new_plugin"] > 0
    assert facts["one_service_process"]


# --------------------------------------------------------------------- inside the namespace


def _pairing(lab: SharedServiceLab) -> OpenCodePairing:
    # Handed the identity on purpose: the adapter's allowlist is what must drop it.
    return OpenCodePairing(
        lab.executable, lab.settings_path, environment=lab.environment | _IDENTITY
    )


def _engines(lab: SharedServiceLab) -> OpenCodeEngines:
    pairing, state = _pairing(lab), lab.root / "state"
    return OpenCodeEngines(
        OpenCodeServer(lab.executable, state, lab.environment),
        SharedOpenCodeServers(pairing, state),
        pairing,
    )


def _profile(
    lab: SharedServiceLab, session: SessionId, server: AgentServerAddress | None
) -> LaunchProfile:
    definition = next(p for p in closed_profiles() if str(p.profile_id) == "opencode")
    return build_launch_profile(
        definition, lab.executable, session, lab.environment, version=VERSION, server=server
    )


async def _launch(
    lab: SharedServiceLab, servers: OpenCodeEngines, session: SessionId
) -> LaunchProfile:
    """The pane production would open: a preview names the conversation, then the address."""
    preview = _profile(lab, session, None)
    address = await servers.ensure(session, lab.project, preview.environment)
    if address is None or not address.shared:
        raise LabFailure("the session was not put on the shared service")
    return _profile(lab, session, address)


async def _control(lab: SharedServiceLab) -> dict[str, Any]:
    activity = lab.root / "state" / "activity"
    activity.mkdir(mode=0o700, parents=True)
    servers = _engines(lab)
    sessions = {key: SessionId.new() for key in ("a", "b")}
    roots = {key: opencode_session_id(str(session)) for key, session in sessions.items()}
    panes = {key: await _launch(lab, servers, session) for key, session in sessions.items()}
    service = lab.service()
    if service is None:
        raise LabFailure("the started service left no live record")
    lab.pair()
    control = OpenCodeControl(servers, activity)
    for key in roots:
        lab.open_pane(key, panes[key].argv, panes[key].environment)
    for key in roots:
        lab.send(key, f"MARKER_{key.upper()}")
    requests = {key: lab.pending(key, roots[key]) for key in roots}

    expected = await control.pending_permission(sessions["b"])
    if expected is None:
        raise LabFailure("the control read no pending approval for b")
    crossed = await control.answer_permission(
        sessions["a"], requests["b"], PermissionAnswer.ONCE, expected=expected
    )
    paired = lab.reply(roots["a"], requests["a"])
    paired_continued = lab.continued("a", roots["a"], "MARKER_A")
    untouched = lab.asks(roots["b"]) == [requests["b"]] and lab.pane_asks("b")
    answered = await control.answer_permission(
        sessions["b"], requests["b"], PermissionAnswer.ONCE, expected=expected
    )
    control_continued = lab.continued("b", roots["b"], "MARKER_B")

    after = lab.service()
    try:
        lab.receipt({"planted": service["password"]})
        refused = False
    except LabFailure:
        refused = True
    return {
        "clean_start_identity_names": lab.identity_names(service["pid"]),
        "requests_distinct": requests["a"] != requests["b"],
        "paired_reply_status": paired,
        "paired_continued_in_its_pane": paired_continued,
        "other_request_untouched": untouched,
        "control_refuses_the_other_sessions_request": not crossed,
        "control_answered": answered,
        "control_continued_in_its_pane": control_continued,
        "continuations": {m: lab.continuations(m) for m in ("MARKER_A", "MARKER_B")},
        "panes_show_only_their_own_turn": "MARKER_B" not in lab.screen("a")
        and "MARKER_A" not in lab.screen("b"),
        "one_service_process": after is not None and after["pid"] == service["pid"],
        "receipt_refuses_a_credential": refused,
    }


async def _restart(lab: SharedServiceLab) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    servers = _engines(lab)
    for name, extra in (("with", _IDENTITY), ("without", {})):
        if not await _pairing(lab).enable():
            raise LabFailure("the shared service did not start")
        service = lab.service()
        if service is None or lab.identity_names(service["pid"]):
            raise LabFailure("the service did not start clean")
        pane = await _launch(lab, servers, SessionId.new())
        lab.open_pane(name, pane.argv, pane.environment | extra)
        if lab.cli("service", "stop") != 0:
            raise LabFailure("the shared service did not stop")
        restarted = lab.service_after(service["pid"])
        if restarted is None:
            raise LabFailure(f"the pane {name} identity did not bring the service back")
        facts[f"restarted_by_a_pane_{name}_identity"] = lab.identity_names(restarted["pid"])
        lab.close_pane(name)
        lab.cli("service", "stop")
    return facts


def _composed_home(lab: SharedServiceLab) -> ProductionPaths:
    """The lab's home as production finds one: its folders, configuration and one project."""
    paths = ProductionPaths.for_home(lab.home)
    paths.ensure_directories(include_unit_directory=False)
    registry = lab.root / "registry.yaml"
    entry = {"path": str(lab.project), "name": "drill", "area": "live", "enabled": True}
    registry.write_text(
        json.dumps({"version": 1, "projects": [entry | {"added": "2026-12-17"}]}),
        encoding="utf-8",
    )
    (lab.root / "dev").mkdir()
    paths.config_path.write_text(
        "[paths]\n"
        f"dev_root = {json.dumps(str(lab.root / 'dev'))}\n"
        f"registry_path = {json.dumps(str(registry))}\n"
        f"database_path = {json.dumps(str(paths.database_path))}\n\n"
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\nactivity_poll_seconds = 30\n",
        encoding="utf-8",
    )
    return paths


def _install_plugin(lab: SharedServiceLab, paths: ProductionPaths, name: str) -> Path:
    """Install the product's plugin with a command that also notes each call it gets."""
    note, command = lab.root / f"{name}.log", lab.root / f"{name}-python"
    command.write_text(
        f'#!/bin/sh\necho called >> "{note}"\nexec "{sys.executable}" "$@"\n', encoding="utf-8"
    )
    command.chmod(0o700)
    install_agent_hooks(
        lab.settings_path.parent / "opencode.json",
        provider="opencode",
        executable=command,
        activity_directory=paths.activity_directory,
    )
    return note


def _calls(note: Path) -> int:
    return len(note.read_text(encoding="utf-8").split()) if note.exists() else 0


async def _managed(lab: SharedServiceLab) -> dict[str, Any]:
    # The rig is the restart drill's: `_local_runtime` and `compose_backend` as production
    # calls them. Found beside this file, which runs as a script in here.
    from test_opencode_restart_pass_ownership import OPENCODE, _Rig, _running, _send

    os.environ.update(lab.environment | {"TMUX_TMPDIR": str(lab.root)})
    paths = _composed_home(lab)
    old = _install_plugin(lab, paths, "old")
    rig = _Rig(paths, open_database(paths.database_path, migrations=MIGRATIONS))
    records = {}
    for key in ("a", "b"):
        outcome = await rig.backend.sessions.launch(
            LaunchCommand(rig.project_id, OPENCODE, f"drill-{key}", key)
        )
        if outcome.server_hold is not None:
            raise LabFailure(f"session {key} was held: {outcome.server_hold}")
        await _running(rig, outcome.record.session_id)
        records[key] = outcome.record
    service = lab.service()
    if service is None:
        raise LabFailure("the launches left no live service")
    roots = {key: opencode_session_id(str(record.session_id)) for key, record in records.items()}
    roots["hand"] = opencode_session_id(str(SessionId.new()))
    lab.open_pane("hand", (str(lab.executable), "--session", roots["hand"]), lab.environment)
    lab.pair()
    labels = {str(record.session_id): key for key, record in records.items()}

    async def turns(markers: dict[str, str]) -> dict[str, dict[str, int]]:
        """One approved turn in every pane at once, and the notices they left."""
        for key, marker in markers.items():
            if key == "hand":
                lab.send(key, marker)
            else:
                await _send(rig, records[key].session_id, f"{marker} hello")
        for key, marker in markers.items():
            asked = await asyncio.to_thread(wait_until, partial(lab.asks, roots[key]), timeout=30)
            if not asked or len(asked) != 1 or lab.reply(roots[key], asked[0]) != 204:
                raise LabFailure(f"the turn in {key} did not ask exactly once")
            went_on = partial(lab.continuations, marker)
            if not await asyncio.to_thread(wait_until, went_on, timeout=30):
                raise LabFailure(f"the turn in {key} did not go on")
        notices: dict[str, dict[str, int]] = {}
        # Every copy of the plugin has reported long before this ends, a duplicate included.
        for _ in range(12):
            await asyncio.sleep(0.5)
            for event in drain_activity(paths.activity_directory):
                counts = notices.setdefault(labels.get(str(event.session_id), "unknown"), {})
                counts[event.kind.value] = counts.get(event.kind.value, 0) + 1
        return notices

    first = await turns({"a": "MARKER_A", "b": "MARKER_B", "hand": "MARKER_C"})
    reported_by_old = _calls(old)
    new = _install_plugin(lab, paths, "new")
    reported_early = _calls(new)
    second = await turns({"a": "MARKER_D", "b": "MARKER_E", "hand": "MARKER_F"})
    after = lab.service()
    if not reported_by_old:
        raise LabFailure("the first plugin reported nothing, so its replacement proves nothing")
    return {
        "on_the_shared_service": {
            key: rig.backend.shared_server(record) for key, record in records.items()
        },
        "service_identity_names": lab.identity_names(service["pid"]),
        "notices": first,
        "reported_by_the_replaced_plugin": _calls(old) - reported_by_old,
        "notices_after_the_update": second,
        "reported_by_the_new_plugin": _calls(new) - reported_early,
        "one_service_process": after is not None and after["pid"] == service["pid"],
    }


if __name__ == "__main__":
    _SCENARIOS = {"control": _control, "restart": _restart, "managed": _managed}
    _scenario, _result = sys.argv[1], Path(sys.argv[2])
    with SharedServiceLab(_result.parent / _scenario) as _lab:
        _facts = asyncio.run(_SCENARIOS[_scenario](_lab))
        _result.write_text(_lab.receipt(_facts), encoding="utf-8")
