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
import time
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from opencode_shared import (
    DELEGATE,
    SLOW,
    VERSION,
    LabFailure,
    SharedServiceLab,
    http,
    run_isolated,
    unavailable,
    wait_until,
)

from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.opencode.shared import (
    _LAUNCHING_SECONDS,
    SharedOpenCodeServers,
    binding_path,
)
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.sqlite.database import (
    open_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tmux.runtime import LaunchProfile
from remote_agents.application.activity import drain_activity
from remote_agents.application.commands import ForceStopCommand, LaunchCommand
from remote_agents.application.prompt_relay import PromptRelay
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


def test_a_service_restart_is_survived_and_an_old_button_answers_nothing(tmp_path: Path) -> None:
    """Session a waits on an approval and b is writing text when the service is stopped."""
    facts = _measured("service-restart", tmp_path)

    assert facts["approval_came_back_under_a_new_id"]
    assert facts["the_old_button_was_refused"]
    assert facts["the_approval_still_waited"]
    assert facts["the_new_button_was_taken"]
    assert facts["continuations"] == 1
    # Recorded for Task 4.1's wording: OpenCode goes on with the answer by itself.
    assert facts["slow_answers"] == 2
    assert facts["the_writing_turn_finished"]


def test_a_stuck_pane_a_stop_and_a_lost_terminal(tmp_path: Path) -> None:
    facts = _measured("recovery", tmp_path)

    assert facts["interrupted"] == "interrupted"
    assert facts["stuck"] == {"a": True, "b": False}
    assert facts["message"] == ["refused", "stuck_pane"]
    assert not facts["message_was_typed"]
    assert facts["reconnect"] == {"a": "reconnected", "b": "not-stuck"}
    assert facts["same_record_after"]
    assert facts["stuck_after"] is False
    assert facts["turn_after_reconnect"] == 1
    # The stop of c: its turn ends, b's approval still waits and a's pane is still open.
    assert facts["stopped_turn_ended"]
    assert facts["others_after_the_stop"] == {"a_live": True, "b_waits": True}
    # Then the tmux server was lost, and the service process that reads all this started twice.
    assert facts["successors"] == {"first": 1, "second": 0}
    assert facts["same_conversation"]
    assert facts["not_nudged"]
    assert facts["answered_in_the_successor"]
    assert facts["turn_after_the_loss"] == 1
    assert facts["one_service_process"]


# --------------------------------------------------------------------- inside the namespace


def test_stopping_a_session_ends_its_subagent_and_no_other_session(tmp_path: Path) -> None:
    """Its own turn is over by then: the subagent works on in a conversation of its own."""
    assert _measured("subagent", tmp_path) == {
        "own_turn_over": True,
        "still_at_work": True,
        "pane_shows_the_subagents_request": True,
        "stuck": False,
        "stop_left_nothing_to_report": True,
        "running_after_the_stop": ["b"],
        "other_waits": True,
        "places_left": ["b"],
    }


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


async def _soon(condition: Callable[[], Awaitable[Any]], *, timeout: float = 30.0) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    while not (value := await condition()):
        if asyncio.get_running_loop().time() > deadline:
            return value
        await asyncio.sleep(0.2)
    return value


async def _composed(lab: SharedServiceLab, *keys: str):
    """The composed runtime with one running session per key, as `_managed` builds it."""
    from test_opencode_restart_pass_ownership import OPENCODE, _Rig, _running

    # The folder above, because a socket path may hold only 107 bytes.
    os.environ.update(lab.environment | {"TMUX_TMPDIR": str(lab.root.parent)})
    paths = _composed_home(lab)
    _install_plugin(lab, paths, "plugin")
    rig = _Rig(paths, open_database(paths.database_path, migrations=MIGRATIONS))
    sessions = {}
    for key in keys:
        outcome = await rig.backend.sessions.launch(
            LaunchCommand(rig.project_id, OPENCODE, f"drill-{key}", key)
        )
        if outcome.server_hold is not None:
            raise LabFailure(f"session {key} was held: {outcome.server_hold}")
        await _running(rig, outcome.record.session_id)
        sessions[key] = outcome.record.session_id
    lab.pair()
    return paths, rig, sessions


async def _service_restart(lab: SharedServiceLab) -> dict[str, Any]:
    from test_opencode_restart_pass_ownership import _send

    _paths, rig, sessions = await _composed(lab, "a", "b")
    use = rig.backend.sessions
    await _send(rig, sessions["a"], "MARKER_A hello")
    before = await _soon(lambda: use.pending_permission(sessions["a"]))
    await _send(rig, sessions["b"], f"{SLOW} hello")

    async def writing() -> bool:
        return "word3" in await rig.terminal.capture(sessions["b"])

    if before is None or not await _soon(writing):
        raise LabFailure("the two turns did not start")
    old = lab.service()
    if old is None or lab.cli("service", "stop") != 0:
        raise LabFailure("the shared service did not stop")
    if await asyncio.to_thread(lab.service_after, old["pid"]) is None:
        raise LabFailure("no pane brought the service back")

    async def asked_again():
        now = await use.pending_permission(sessions["a"])
        return now if now is not None and now.request_id != before.request_id else None

    after = await _soon(asked_again)
    if after is None:
        raise LabFailure("the approval did not come back")

    async def press(shown) -> bool:
        return await use.answer_permission(
            sessions["a"], shown.request_id, PermissionAnswer.ONCE, expected=shown
        )

    old_taken = await press(before)
    still = await use.pending_permission(sessions["a"])
    new_taken = await press(after)
    went_on = await asyncio.to_thread(wait_until, partial(lab.continuations, "MARKER_A"))

    async def finished() -> bool:
        return await use.working(sessions["b"]) is False

    return {
        "approval_came_back_under_a_new_id": True,
        "the_old_button_was_refused": not old_taken,
        "the_approval_still_waited": still is not None and still.request_id == after.request_id,
        "the_new_button_was_taken": new_taken,
        "continuations": went_on,
        "the_writing_turn_finished": await _soon(finished, timeout=60),
        "slow_answers": lab.slow_answers,
    }


async def _recovery(lab: SharedServiceLab) -> dict[str, Any]:
    from test_opencode_restart_pass_ownership import (
        _close_tmux,
        _restart,
        _Rig,
        _running,
        _send,
    )

    paths, rig, sessions = await _composed(lab, "a", "b", "c")
    use, reconnect = rig.backend.sessions, rig.backend.pane_reconnect
    service = lab.service()
    for key in sessions:
        await _send(rig, sessions[key], f"MARKER_{key.upper()} hello")
    for key in sessions:
        if await _soon(partial(use.pending_permission, sessions[key])) is None:
            raise LabFailure(f"session {key} never asked")

    started = await use.turn_started_at(sessions["a"])
    interrupted = await use.interrupt(sessions["a"], expected_started_at=started)
    stuck = {
        "a": await _soon(partial(reconnect.stale, sessions["a"])),
        "b": await reconnect.stale(sessions["b"]),
    }
    relay = PromptRelay(
        rig.terminal,
        SQLiteQueuedPromptStore(open_ui_database(ui_database_path(paths.database_path))),
        rig.store,
        queues_for=lambda _profile: True,
        stuck=reconnect.stale,
    )
    message = await relay.submit(sessions["a"], "NEVER_TYPED")
    typed = "NEVER_TYPED" in await rig.terminal.capture(sessions["a"])
    record = await rig.store.get(sessions["a"])
    outcomes = {key: (await reconnect.reconnect(sessions[key])).value for key in ("a", "b")}
    same = await rig.store.get(sessions["a"]) == record
    stuck_after = await reconnect.stale(sessions["a"])

    async def approve(session: SessionId, marker: str) -> tuple[bool, int]:
        shown = await _soon(partial(use.pending_permission, session))
        if shown is None:
            raise LabFailure(f"{marker} never asked")
        taken = await use.answer_permission(
            session, shown.request_id, PermissionAnswer.ONCE, expected=shown
        )
        await asyncio.to_thread(wait_until, partial(lab.continuations, marker))
        return taken, lab.continuations(marker)

    await _send(rig, sessions["a"], "MARKER_D hello")
    _, after_reconnect = await approve(sessions["a"], "MARKER_D")

    await use.force_stop(ForceStopCommand(sessions["c"]))
    ended = lab.asks(opencode_session_id(str(sessions["c"]))) == [] and not await _active(
        lab, sessions["c"]
    )
    left = await rig.terminal.inspect(sessions["a"])
    others = {
        "a_live": left is not None and left.live,
        "b_waits": await use.pending_permission(sessions["b"]) is not None,
    }

    async def idle() -> bool:
        return await use.working(sessions["a"]) is False

    await _soon(idle)
    # A young binding belongs to a session that may still be starting, and is never taken.
    bound = binding_path(paths.state_directory, sessions["b"])

    async def old_enough() -> bool:
        return time.time() - bound.stat().st_mtime > _LAUNCHING_SECONDS

    await _soon(old_enough, timeout=2 * _LAUNCHING_SECONDS)
    await _close_tmux()
    rig.connection.close()
    rig = _Rig(paths, open_database(paths.database_path, migrations=MIGRATIONS))
    use = rig.backend.sessions
    first = await _restart(rig)
    second = await _restart(rig)
    if len(first) != 1:
        raise LabFailure(f"{len(first)} sessions came back")
    (successor,) = first
    await _running(rig, successor)
    root = opencode_session_id(str(sessions["b"]))
    conversation = await rig.runtime.servers["opencode"].conversation(successor)
    taken, after_loss = await approve(successor, "MARKER_B")
    prompts = http(f"/api/session/{root}/message", password=lab.token)[1]
    after = lab.service()
    return {
        "interrupted": interrupted.value,
        "stuck": stuck,
        "message": [message.outcome.value, message.reason.value if message.reason else None],
        "message_was_typed": typed,
        "reconnect": outcomes,
        "same_record_after": same,
        "stuck_after": stuck_after,
        "turn_after_reconnect": after_reconnect,
        "stopped_turn_ended": ended,
        "others_after_the_stop": others,
        "successors": {"first": len(first), "second": len(second)},
        "same_conversation": conversation == root,
        "not_nudged": json.dumps(prompts).count('"type": "user"') == 1,
        "answered_in_the_successor": taken,
        "turn_after_the_loss": after_loss,
        "one_service_process": after is not None and after["pid"] == service["pid"],
    }


async def _subagent(lab: SharedServiceLab) -> dict[str, Any]:
    from test_opencode_restart_pass_ownership import _send

    paths, rig, sessions = await _composed(lab, "a", "b")
    use, control = (
        rig.backend.sessions,
        OpenCodeControl(rig.runtime.servers["opencode"], paths.activity_directory),
    )
    roots = {opencode_session_id(str(session)): key for key, session in sessions.items()}
    await _send(rig, sessions["b"], "MARKER_B hello")
    await _send(rig, sessions["a"], f"{DELEGATE} hello")
    if await _soon(partial(use.pending_permission, sessions["b"])) is None:
        raise LabFailure("session b never asked")

    async def delegated() -> bool:
        return (
            await control.asking(sessions["a"]) is True
            and await control.working(sessions["a"]) is False
            and "Allow once" in await rig.terminal.capture(sessions["a"])
        )

    if not await _soon(delegated):
        raise LabFailure("the subagent never asked")
    facts = {
        "own_turn_over": await control.working(sessions["a"]) is False,
        "still_at_work": await control.at_work(sessions["a"]),
        "pane_shows_the_subagents_request": await rig.terminal.shows_dialog(sessions["a"]),
        "stuck": await rig.backend.pane_reconnect.stale(sessions["a"]),
    }
    stopped = await use.force_stop(ForceStopCommand(sessions["a"]))
    await asyncio.sleep(2)  # a parent that was woken would have started its turn by now
    running = http("/api/session/active", password=lab.token)[1]["data"]
    return facts | {
        "stop_left_nothing_to_report": stopped.detail == "",
        "running_after_the_stop": [roots.get(each, "another") for each in running],
        "other_waits": await use.pending_permission(sessions["b"]) is not None,
        "places_left": [
            key
            for key, session in sessions.items()
            if binding_path(paths.state_directory, session).exists()
        ],
    }


async def _active(lab: SharedServiceLab, session: SessionId) -> bool:
    status, answer = http("/api/session/active", password=lab.token)
    if status != 200:
        raise LabFailure(f"the active conversations answered {status}")
    return opencode_session_id(str(session)) in answer["data"]


if __name__ == "__main__":
    _SCENARIOS = {
        "control": _control,
        "restart": _restart,
        "managed": _managed,
        "service-restart": _service_restart,
        "recovery": _recovery,
        "subagent": _subagent,
    }
    _scenario, _result = sys.argv[1], Path(sys.argv[2])
    with SharedServiceLab(_result.parent / _scenario) as _lab:
        _facts = asyncio.run(_SCENARIOS[_scenario](_lab))
        _result.write_text(_lab.receipt(_facts), encoding="utf-8")
