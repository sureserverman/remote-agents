"""OpenCode 2's shared service can host managed sessions, measured on the installed CLI.

Each drill runs in private network and process namespaces with a throwaway home and a loopback
model (`tests/support/opencode_shared.py`). It proves the local protocol only: nothing here
says anything about a phone, the internet or a paid account.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
from opencode_shared import LabFailure, SharedServiceLab, run_isolated, unavailable

from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.agent_server import AgentServerAddress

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


# --------------------------------------------------------------------- inside the namespace


def _pairing(lab: SharedServiceLab) -> OpenCodePairing:
    # Handed the identity on purpose: the adapter's allowlist is what must drop it.
    return OpenCodePairing(
        lab.executable, lab.settings_path, environment=lab.environment | _IDENTITY
    )


class _OnTheService:
    """Both sessions' engine: the shared service, as its own record describes it."""

    def __init__(self, lab: SharedServiceLab, conversations: dict[SessionId, str]) -> None:
        self._lab = lab
        self._conversations = conversations

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        record = self._lab.service()
        if record is None or session_id not in self._conversations:
            return None
        return AgentServerAddress(record["url"].rstrip("/"), record["password"])

    async def conversation(self, session_id: SessionId) -> str | None:
        return self._conversations.get(session_id)


async def _control(lab: SharedServiceLab) -> dict[str, Any]:
    if not await _pairing(lab).enable():
        raise LabFailure("the shared service did not start")
    service = lab.service()
    if service is None:
        raise LabFailure("the started service left no live record")
    lab.pair()

    sessions = {key: SessionId.new() for key in ("a", "b")}
    roots = {key: opencode_session_id(str(session)) for key, session in sessions.items()}
    activity = lab.root / "activity"
    activity.mkdir(mode=0o700)
    control = OpenCodeControl(
        _OnTheService(lab, {sessions[key]: roots[key] for key in roots}), activity
    )
    for key in roots:
        lab.open_pane(key, (str(lab.executable), "--session", roots[key]), lab.environment)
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
    for name, extra in (("with", _IDENTITY), ("without", {})):
        if not await _pairing(lab).enable():
            raise LabFailure("the shared service did not start")
        service = lab.service()
        if service is None or lab.identity_names(service["pid"]):
            raise LabFailure("the service did not start clean")
        argv = (str(lab.executable), "--session", opencode_session_id(str(SessionId.new())))
        lab.open_pane(name, argv, lab.environment | extra)
        if lab.cli("service", "stop") != 0:
            raise LabFailure("the shared service did not stop")
        restarted = lab.service_after(service["pid"])
        if restarted is None:
            raise LabFailure(f"the pane {name} identity did not bring the service back")
        facts[f"restarted_by_a_pane_{name}_identity"] = lab.identity_names(restarted["pid"])
        lab.close_pane(name)
        lab.cli("service", "stop")
    return facts


if __name__ == "__main__":
    _scenario, _result = sys.argv[1], Path(sys.argv[2])
    with SharedServiceLab(_result.parent / _scenario) as _lab:
        _facts = asyncio.run({"control": _control, "restart": _restart}[_scenario](_lab))
        _result.write_text(_lab.receipt(_facts), encoding="utf-8")
