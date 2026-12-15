"""Answering one OpenCode ask: what is pending, in this project's words, and one answer.

The transport is faked, so what is asserted is the adapter's reading and its decisions: which
route each action takes, which fields become the prompt, that an absent server is "nothing
pending" rather than an error, and that the request identifier is used but never kept.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.agent_server import AgentServerAddress


class FakeServers:
    def __init__(self, address: AgentServerAddress | None) -> None:
        self.address_value = address

    async def ensure(self, session_id, folder, environment):  # noqa: ANN001 - test double
        return self.address_value

    async def address(self, session_id):  # noqa: ANN001 - test double
        return self.address_value

    async def stop(self, session_id) -> None:  # noqa: ANN001 - test double
        return None


def _control(
    address: AgentServerAddress | None = AgentServerAddress("http://127.0.0.1:9", "pw"),
    *,
    responses: Mapping[tuple[str, str], tuple[int, object]] | None = None,
    seen: list[tuple[str, str, object]] | None = None,
    activity_directory=None,
) -> OpenCodeControl:
    calls = seen if seen is not None else []

    async def call(method: str, path: str, body: Mapping[str, object] | None):
        calls.append((method, path, body))
        for (wanted_method, wanted_path), answer in (responses or {}).items():
            if (wanted_method, wanted_path) == (method, path):
                return answer
        return 204, None

    def factory(address_value: AgentServerAddress) -> OpenCodeApi:
        return OpenCodeApi(address_value, call=call)

    return OpenCodeControl(
        servers=FakeServers(address),
        activity_directory=activity_directory,
        api_factory=factory,
    )


def test_a_pending_permission_is_read_with_its_command() -> None:
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/permission"
    control = _control(
        responses={
            ("GET", path): (
                200,
                {"data": [{"id": "per_1", "action": "shell", "resources": ["echo proof"]}]},
            )
        }
    )

    pending = asyncio.run(control.pending_permission(session))

    assert pending is not None
    assert pending.request_id == "per_1"
    assert pending.action == "shell"
    assert pending.resources == ("echo proof",)


def test_no_server_is_nothing_pending_not_an_error() -> None:
    control = _control(address=None)

    assert asyncio.run(control.pending_permission(SessionId.new())) is None
    assert asyncio.run(control.pending_form(SessionId.new())) is None
    assert (
        asyncio.run(control.answer_permission(SessionId.new(), "per_1", PermissionAnswer.ONCE))
        is False
    )


def test_an_answer_takes_the_measured_decision_tokens() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)

    assert asyncio.run(control.answer_permission(session, "per_1", PermissionAnswer.ONCE))
    assert asyncio.run(control.answer_permission(session, "per_1", PermissionAnswer.ALWAYS))
    assert asyncio.run(control.answer_permission(session, "per_1", PermissionAnswer.REJECT))

    bodies = [body for _method, _path, body in seen]
    assert bodies == [
        {"decision": "once"},
        {"decision": "always"},
        {"decision": "reject"},
    ]
    assert seen[0][1] == f"/api/session/{conversation}/permission/per_1/reply"


def test_a_pending_form_carries_its_question_and_options() -> None:
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/form"
    control = _control(
        responses={
            ("GET", path): (
                200,
                {
                    "data": [
                        {
                            "id": "frm_1",
                            "title": "Questions",
                            "fields": [
                                {
                                    "key": "q0",
                                    "description": "Which target should the drill use?",
                                    "options": [
                                        {"value": "Local", "label": "Local"},
                                        {"value": "Remote", "label": "Remote"},
                                    ],
                                }
                            ],
                        }
                    ]
                },
            )
        }
    )

    pending = asyncio.run(control.pending_form(session))

    assert pending is not None
    assert pending.form_id == "frm_1"
    assert pending.question == "Which target should the drill use?"
    assert pending.options == (("Local", "Local"), ("Remote", "Remote"))
    assert pending.fields[0].type == "string"


def test_a_form_answer_is_sent_by_field_key() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)

    assert asyncio.run(control.answer_form(session, "frm_1", {"q0": "Remote"}))

    assert seen == [
        ("POST", f"/api/session/{conversation}/form/frm_1/reply", {"answer": {"q0": "Remote"}})
    ]


def test_the_request_id_is_not_kept_by_the_adapter() -> None:
    """Nothing in this module stores a request id; the record the surfaces hold is the session."""
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/permission"
    control = _control(
        responses={
            ("GET", path): (200, {"data": [{"id": "per_secret_identifier", "action": "shell"}]})
        }
    )

    pending = asyncio.run(control.pending_permission(session))
    assert pending is not None
    asyncio.run(control.answer_permission(session, pending.request_id, PermissionAnswer.ONCE))

    rendered = repr(control)
    assert "per_secret_identifier" not in rendered


def test_a_resumed_session_is_addressed_by_the_mark_it_left(tmp_path) -> None:
    """The review's finding: after a resume, the control looked under the new UUID."""
    session = SessionId.new()
    directory = tmp_path / "activity"
    directory.mkdir()
    FileConversationMarks(directory).record(str(session), "ses_source_conversation")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen, activity_directory=directory)

    asyncio.run(control.pending_permission(session))

    paths = [path for _method, path, _body in seen]
    assert any("ses_source_conversation" in path for path in paths), paths
    assert not any(str(session).replace("-", "") in path for path in paths), paths


def test_a_server_that_does_not_hold_the_conversation_has_nothing_pending() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    control = _control(
        responses={("GET", f"/api/session/{conversation}"): (404, {"_tag": "NotFound"})}
    )

    assert asyncio.run(control.pending_permission(session)) is None
    assert asyncio.run(control.pending_form(session)) is None


def test_an_interrupt_posts_to_the_measured_route_and_needs_the_acknowledgement() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(
        seen=seen,
        responses={
            ("POST", f"/api/session/{conversation}/interrupt"): (200, {"interrupted": True})
        },
    )

    assert asyncio.run(control.interrupt(session)) is True
    assert seen == [("POST", f"/api/session/{conversation}/interrupt", {})]


def test_an_interrupt_without_the_providers_acknowledgement_is_not_success() -> None:
    """Measured on 2.5.1: only `{"interrupted":true}` on 200 is an interrupt."""
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/interrupt"
    for answer in ((200, {}), (200, {"interrupted": False}), (204, None), (500, None)):
        control = _control(responses={("POST", path): answer})
        assert asyncio.run(control.interrupt(session)) is False, answer


def test_no_server_is_no_interrupt() -> None:
    control = _control(address=None)

    assert asyncio.run(control.interrupt(SessionId.new())) is False


def test_a_form_option_carries_the_providers_own_description() -> None:
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/form"
    control = _control(
        responses={
            ("GET", path): (
                200,
                {
                    "data": [
                        {
                            "id": "frm_1",
                            "title": "Questions",
                            "fields": [
                                {
                                    "key": "q0",
                                    "type": "string",
                                    "title": "Target",
                                    "options": [
                                        {
                                            "value": "local",
                                            "label": "Local machine",
                                            "description": "this host only",
                                        },
                                        {"value": "remote", "label": "Remote host"},
                                    ],
                                    "custom": True,
                                }
                            ],
                        }
                    ]
                },
            )
        }
    )

    form = asyncio.run(control.pending_form(session))

    assert form is not None
    first, second = form.fields[0].options
    assert (first.value, first.label, first.description) == (
        "local",
        "Local machine",
        "this host only",
    )
    assert second.description is None, "an option with no description keeps none"
