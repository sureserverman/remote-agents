"""Answering one OpenCode ask: what is pending, in this project's words, and one answer.

The transport is faked, so what is asserted is the adapter's reading and its decisions: which
route each action takes, which fields become the prompt, that an absent server is "nothing
pending" rather than an error, and that the request identifier is used but never kept.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import pytest

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl, _field
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileConversationOwners
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.model_default import ModelDefaultOutcome


class FakeServers:
    def __init__(self, address: AgentServerAddress | None) -> None:
        self.address_value = address
        #: What the launch record says the conversation is. None models a host with no record.
        self.conversation_value: str | None = None

    async def ensure(self, session_id, folder, environment, *, live=None):  # noqa: ANN001 - test double
        return self.address_value

    async def address(self, session_id):  # noqa: ANN001 - test double
        return self.address_value

    async def stop(self, session_id) -> None:  # noqa: ANN001 - test double
        return None

    async def conversation(self, session_id):  # noqa: ANN001 - test double
        return self.conversation_value


def _control(
    address: AgentServerAddress | None = AgentServerAddress("http://127.0.0.1:9", "pw"),
    *,
    responses: Mapping[tuple[str, str], tuple[int, object]] | None = None,
    seen: list[tuple[str, str, object]] | None = None,
    activity_directory=None,
    servers: FakeServers | None = None,
) -> OpenCodeControl:
    calls = seen if seen is not None else []

    async def call(method: str, path: str, body: Mapping[str, object] | None):
        calls.append((method, path, body))
        for (wanted_method, wanted_path), answer in (responses or {}).items():
            if (wanted_method, wanted_path) == (method, path):
                return answer
        if method == "GET" and path.startswith("/api/session/") and path.count("/") == 3:
            return 200, {"id": path.rsplit("/", 1)[1]}
        return 204, None

    def factory(address_value: AgentServerAddress) -> OpenCodeApi:
        return OpenCodeApi(address_value, call=call)

    return OpenCodeControl(
        servers=servers if servers is not None else FakeServers(address),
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
    assert asyncio.run(control.pending_permission(SessionId.new())) is None


def _pending_rows(conversation):
    root = f"/api/session/{conversation}"
    return {
        ("GET", root + "/permission"): (200, {"data": [{"id": "per_1", "save": ["echo *"]}]}),
        ("GET", root + "/form"): (
            200,
            {
                "data": [
                    {"id": "frm_1", "fields": [{"key": "q0", "type": "string", "custom": True}]}
                ]
            },
        ),
    }


def test_an_answer_takes_the_measured_decision_tokens() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen, responses=_pending_rows(conversation))
    ask = asyncio.run(control.pending_permission(session))
    assert ask

    assert asyncio.run(
        control.answer_permission(session, "per_1", PermissionAnswer.ONCE, expected=ask)
    )
    assert asyncio.run(
        control.answer_permission(session, "per_1", PermissionAnswer.ALWAYS, expected=ask)
    )
    assert asyncio.run(
        control.answer_permission(session, "per_1", PermissionAnswer.REJECT, expected=ask)
    )

    seen = [call for call in seen if call[0] == "POST"]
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
    control = _control(seen=seen, responses=_pending_rows(conversation))
    question = asyncio.run(control.pending_form(session))
    assert question
    assert asyncio.run(control.answer_form(session, "frm_1", {"q0": "Remote"}, expected=question))

    assert [call for call in seen if call[0] == "POST"] == [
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
    asyncio.run(
        control.answer_permission(
            session, pending.request_id, PermissionAnswer.ONCE, expected=pending
        )
    )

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


@pytest.mark.parametrize(
    ("changed", "whole"),
    [
        ({}, True),
        ({"description": "Keep it,\n  or drop it?"}, True),
        ({"description": "x" * 241}, False),
        ({"title": "a\u202eb"}, False),
        ({"options": [{"value": "a", "label": "a\u200bb"}]}, False),
        ({"options": [{"value": "a\u200bb"}]}, False),
        ({"options": [{"value": "a", "label": "a", "description": "x" * 241}]}, False),
    ],
    ids=["plain", "lines", "long", "hidden title", "hidden label", "hidden value", "long meaning"],
)
def test_a_field_says_whether_its_words_are_all_there(changed, whole) -> None:
    """A notice answers in one press only what it shows whole."""
    field = _field({"key": "q", "options": [{"value": "a", "label": "A"}], **changed})
    assert field is not None and field.whole is whole


def _inbox_row(conversation: str, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "msg_1",
        "sessionID": conversation,
        "type": "user",
        "payload": {"text": "queued-one"},
        "delivery": "queue",
    }
    row.update(overrides)
    return row


def test_the_provider_queue_is_read_as_user_prompts_in_order() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    control = _control(
        responses={
            ("GET", f"/api/session/{conversation}/inbox"): (
                200,
                {
                    "data": [
                        _inbox_row(conversation),
                        _inbox_row(conversation, id="msg_2", delivery="steer"),
                        # The agent's own entries are not the owner's prompts.
                        _inbox_row(conversation, id="msg_3", type="compaction"),
                    ]
                },
            )
        }
    )

    items = asyncio.run(control.queued(session))

    assert items is not None
    assert [(item.item_id, item.delivery, item.text) for item in items] == [
        ("msg_1", "queue", "queued-one"),
        ("msg_2", "steer", "queued-one"),
    ]


def test_a_row_for_another_session_or_an_unmeasured_delivery_is_not_bound() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    control = _control(
        responses={
            ("GET", f"/api/session/{conversation}/inbox"): (
                200,
                {
                    "data": [
                        _inbox_row("ses_somewhere-else"),
                        _inbox_row(conversation, id="msg_2", delivery="immediate"),
                        _inbox_row(conversation, id="msg_3", payload={}),
                    ]
                },
            )
        }
    )

    assert asyncio.run(control.queued(session)) is None


def test_an_unreadable_inbox_is_not_an_empty_one() -> None:
    """A failed read must not let a confirmation read an error as an absence."""
    session = SessionId.new()
    for answer in ((500, None), (200, {}), (200, {"data": "nope"})):
        control = _control(
            responses={
                ("GET", f"/api/session/{'ses_' + str(session).replace('-', '')}/inbox"): answer
            }
        )
        assert asyncio.run(control.queued(session)) is None, answer


def test_enqueue_sends_the_measured_identifier_shape() -> None:
    """2.5.1 answers 400 "Expected a string starting with msg_"; the adapter composes it."""
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(
        seen=seen,
        responses={
            ("POST", f"/api/session/{conversation}/prompt"): (200, {"data": {"id": "msg_t"}})
        },
    )

    assert asyncio.run(control.enqueue(session, "new text", token="abc123", delivery="queue"))
    assert [call for call in seen if call[0] == "POST"] == [
        (
            "POST",
            f"/api/session/{conversation}/prompt",
            {"id": "msg_abc123", "text": "new text", "delivery": "queue"},
        )
    ]


def test_an_enqueue_without_the_created_item_is_not_success() -> None:
    session = SessionId.new()
    path = f"/api/session/{'ses_' + str(session).replace('-', '')}/prompt"
    for answer in ((200, {}), (400, None), (500, None)):
        control = _control(responses={("POST", path): answer})
        assert not asyncio.run(control.enqueue(session, "t", token="x", delivery="queue")), answer


def test_cancelling_a_provider_item_uses_the_inbox_route() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)

    assert asyncio.run(control.cancel_queued(session, "msg_1"))
    assert seen == [("DELETE", f"/api/session/{conversation}/inbox/msg_1", None)]


def test_set_model_sends_the_nested_model_envelope_with_the_variant() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)

    outcome = asyncio.run(control.set_model_default(session, "proof/second", "high"))

    assert outcome.applied is True and outcome.reason is None
    posts = [call for call in seen if call[0] == "POST"]
    assert posts == [
        (
            "POST",
            f"/api/session/{conversation}/model",
            {"model": {"id": "second", "providerID": "proof", "variant": "high"}},
        )
    ]


def test_set_model_omits_an_unset_variant() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)

    assert asyncio.run(control.set_model_default(session, "proof/second")).applied is True

    posts = [call for call in seen if call[0] == "POST"]
    assert posts == [
        (
            "POST",
            f"/api/session/{conversation}/model",
            {"model": {"id": "second", "providerID": "proof"}},
        )
    ]


def test_set_model_distinguishes_permanent_refusals_from_transient_ones() -> None:
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(seen=seen)
    missing_provider = asyncio.run(control.set_model_default(session, "second", "high"))
    assert not missing_provider.applied and not missing_provider.retryable
    assert missing_provider.reason and "provider/model" in missing_provider.reason
    assert not [call for call in seen if call[0] == "POST"]

    refused = _control(
        seen=seen,
        responses={
            ("POST", f"/api/session/{conversation}/model"): (400, {"error": "bad model"}),
        },
    )
    outcome = asyncio.run(refused.set_model_default(session, "proof/second", "high"))
    assert not outcome.applied and not outcome.retryable
    assert outcome.reason and "400" in outcome.reason

    transient = _control(
        seen=seen,
        responses={
            ("POST", f"/api/session/{conversation}/model"): (503, {"error": "unavailable"}),
        },
    )
    outcome = asyncio.run(transient.set_model_default(session, "proof/second", "high"))
    assert not outcome.applied and outcome.retryable
    assert outcome.reason and "503" in outcome.reason

    no_server = _control(address=None)
    outcome = asyncio.run(no_server.set_model_default(session, "proof/second", "high"))
    assert not outcome.applied and outcome.retryable
    assert outcome.reason and "server" in outcome.reason


def test_a_conversation_the_server_does_not_have_yet_is_no_refusal() -> None:
    """OpenCode creates it at the first prompt, so there is nothing to refuse until then."""
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    seen: list[tuple[str, str, object]] = []
    control = _control(
        seen=seen,
        responses={("GET", f"/api/session/{conversation}"): (404, {"_tag": "NotFound"})},
    )
    outcome = asyncio.run(control.set_model_default(session, "proof/second", "high"))
    assert outcome == ModelDefaultOutcome.no_conversation_yet()
    assert not outcome.applied
    assert not [call for call in seen if call[0] == "POST"]


def test_a_resumed_sessions_controls_address_the_launch_conversation(tmp_path) -> None:
    """Before the first mark, the server record is what says which conversation this is.

    Measured 2026-12-16: the successor's engine held the ask while a control derived from the
    successor's own id asked a root that never ran anything.
    """
    session = SessionId.new()
    conversation = "ses_source-conversation"
    served = FakeServers(AgentServerAddress("http://127.0.0.1:9", "pw"))
    served.conversation_value = conversation
    calls = []
    control = _control(
        activity_directory=tmp_path,
        servers=served,
        seen=calls,
        responses=_pending_rows(conversation),
    )
    ask = asyncio.run(control.pending_permission(session))
    question = asyncio.run(control.pending_form(session))
    assert ask and question
    assert asyncio.run(
        control.answer_permission(session, "per_1", PermissionAnswer.ONCE, expected=ask)
    )
    assert asyncio.run(control.answer_form(session, "frm_1", {"q0": "choice"}, expected=question))
    assert asyncio.run(control.cancel_form(session, "frm_1", expected=question))
    assert [(method, path) for method, path, _ in calls] == [
        (method, f"/api/session/{conversation}" + suffix)
        for method, suffix in [
            ("GET", ""),
            ("GET", "/permission"),
            ("GET", ""),
            ("GET", "/form"),
            ("GET", "/permission"),
            ("POST", "/permission/per_1/reply"),
            ("GET", "/form"),
            ("POST", "/form/frm_1/reply"),
            ("GET", "/form"),
            ("DELETE", "/form/frm_1"),
        ]
    ]


async def test_unverified_session_never_queries_pending_rows():
    session = SessionId.new()
    path = f"/api/session/ses_{session.value.hex}"
    for status in (0, 401, 404, 500):
        calls = []
        control = _control(seen=calls, responses={("GET", path): (status, None)})
        assert await control.pending_form(session) is None
        assert await control.pending_permission(session) is None
        assert calls == [("GET", path, None)] * 2


async def test_changed_form_suffix_and_malformed_requests_are_not_silently_normalized():
    session = SessionId.new()
    root = f"/api/session/ses_{session.value.hex}"
    field = {
        "type": "string",
        "key": "q",
        "options": [{"value": "yes"}],
        "description": "x" * 300 + "a",
    }
    row = {"id": "frm_test", "fields": [field]}
    request = {"id": "per_test", "resources": ["shown", None], "save": ["*"]}
    control = _control(
        responses={
            ("GET", root + "/form"): (200, {"data": [row]}),
            ("GET", root + "/permission"): (200, {"data": [request]}),
        }
    )
    before = await control.pending_form(session)
    field["description"] = "x" * 300 + "b"
    assert before is not None and before != await control.pending_form(session)
    row["fields"].append({})
    assert await control.pending_form(session) is None
    assert await control.pending_permission(session) is None
    request.update(resources=["shown"], save=["ok", None])
    assert await control.pending_permission(session) is None


def test_a_malformed_active_map_is_not_idle() -> None:
    """A 200 this project cannot read must not read as "nothing is running"."""
    session = SessionId.new()
    conversation = "ses_" + str(session).replace("-", "")
    for answer in (
        (200, {}),
        (200, {"data": []}),
        (500, None),
        (200, {"data": "nope"}),
        (200, {"data": {conversation: None}}),
        (200, {"data": {conversation: {}}}),
        (200, {"data": {conversation: {"type": "unknown"}}}),
    ):
        control = _control(responses={("GET", "/api/session/active"): answer})
        assert asyncio.run(control.working(session)) is None, answer
    idle = _control(responses={("GET", "/api/session/active"): (200, {"data": {}})})
    assert asyncio.run(idle.working(session)) is False, "a well-formed empty map is idle"
    running = _control(
        responses={
            ("GET", "/api/session/active"): (200, {"data": {conversation: {"type": "running"}}})
        }
    )
    assert asyncio.run(running.working(session)) is True


async def test_conflicting_conversation_evidence_holds_reads_and_actions(tmp_path):
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    session = SessionId.new()
    server = FakeServers(AgentServerAddress("http://127.0.0.1:9", "pw"))
    server.conversation_value = "ses_current"
    FileConversationMarks(tmp_path).record(str(session), "ses_prior")
    calls = []
    control = _control(
        servers=server,
        activity_directory=tmp_path,
        seen=calls,
        responses={
            ("GET", "/api/session/active"): (200, {"data": {"ses_current": {"type": "running"}}})
        },
    )
    assert await control.working(session) is None
    assert await control.pending_permission(session) is None
    assert not calls


def test_session_transport_disables_proxy_redirect_and_oversized_answers(monkeypatch):
    import io
    import urllib.request

    from remote_agents.adapters.agents.opencode.api import request_sync

    class Answer(io.BytesIO):
        status = 200

    class Local:
        def open(self, request, timeout):
            return Answer(b"123456")

    def opener(proxy, redirect):
        assert proxy.proxies == {}
        assert redirect.redirect_request(None, None, 302, "", {}, "https://example.invalid") is None
        return Local()

    monkeypatch.setattr(urllib.request, "build_opener", opener)
    address = AgentServerAddress("http://127.0.0.1:9", "dummy")
    assert request_sync(address, "POST", "/test", {}, 1, max_bytes=5) == (0, None)
    assert request_sync(address, "POST", "/test", {}, 1, max_bytes=6) == (200, 123456)
    assert "dummy" not in repr(address)


async def test_adapter_checks_the_reviewed_row_again_at_the_write_boundary():
    session = SessionId.new()
    root = f"/api/session/ses_{session.value.hex}"
    permission = {"id": "per_x", "action": "shell", "resources": ["echo original"]}
    form = {"id": "frm_x", "fields": [{"key": "q", "type": "string", "custom": True}]}
    calls = []
    control = _control(
        seen=calls,
        responses={
            ("GET", root + "/permission"): (200, {"data": [permission]}),
            ("GET", root + "/form"): (200, {"data": [form]}),
        },
    )
    request = await control.pending_permission(session)
    question = await control.pending_form(session)
    assert request and question
    permission["resources"] = ["echo changed"]
    form["title"] = "Changed"
    assert not await control.answer_permission(
        session, "per_x", PermissionAnswer.ONCE, expected=request
    )
    assert not await control.answer_form(session, "frm_x", {"q": "yes"}, expected=question)
    assert not await control.cancel_form(session, "frm_x", expected=question)
    assert all(method == "GET" for method, *_ in calls)


async def test_an_incomplete_or_ambiguous_list_cannot_prove_absence_or_bind_a_request():
    session = SessionId.new()
    conversation = f"ses_{session.value.hex}"
    root = "/api/session/" + conversation
    request = {"id": "per_1", "resources": ["echo text"]}
    item = _inbox_row(conversation)
    for rows in ([None, item], [item, item], [{"type": "user", "id": "msg_1"}]):
        control = _control(
            responses={
                ("GET", root + "/inbox"): (200, {"data": rows}),
                ("GET", root + "/permission"): (200, {"data": [None, request]}),
            }
        )
        assert await control.queued(session) is None
        assert await control.pending_permission(session) is None


async def test_cancel_distinguishes_transport_failure_and_provider_refusal():
    session = SessionId.new()
    path = f"/api/session/ses_{session.value.hex}/inbox/msg_1"
    for code, expected in ((0, None), (503, None), (403, False), (408, None), (204, True)):
        control = _control(responses={("DELETE", path): (code, None)})
        assert await control.cancel_queued(session, "msg_1") is expected


async def test_invalid_and_duplicate_ask_identifiers_are_not_routable():
    session = SessionId.new()
    root = f"/api/session/ses_{session.value.hex}"
    ask = {"id": "per_1", "resources": ["shown"]}
    form = {"id": "frm_1", "fields": [{"key": "a", "type": False, "custom": True}]}
    for rows in ([ask, ask], [{**ask, "id": "other/path"}]):
        control = _control(
            responses={
                ("GET", root + "/permission"): (200, {"data": rows}),
                ("GET", root + "/form"): (200, {"data": [form]}),
            }
        )
        assert await control.pending_permission(session) is None
        assert await control.pending_form(session) is None


# -- a server that restarted kept its address and its password, and none of its requests --


def _restartable(answered: list[str], *, held: int = 200):
    """One control over a server whose `instance` a test can change, as a restart does."""
    root = "ses_root"
    row = {"id": "per_1", "sessionID": root, "action": "shell", "resources": ["ls"], "save": []}
    form = {"id": "frm_1", "sessionID": root, "fields": [{"key": "k", "type": "string"}]}

    async def call(method, path, body):
        if method != "GET":
            answered.append(path)
            return 200, {"data": {}}
        if held != 200:
            return held, None
        rows = {"permission": [row], "form": [form], "inbox": []}
        return 200, {"data": rows.get(path.rsplit("/", 1)[1], {})}

    servers = FakeServers(AgentServerAddress("http://127.0.0.1:9", "pw", "run-1"))
    servers.conversation_value = root
    control = OpenCodeControl(servers, api_factory=lambda address: OpenCodeApi(address, call=call))
    return control, servers


async def test_an_answer_bound_before_a_restart_is_refused_and_the_fresh_one_is_sent_once():
    answered: list[str] = []
    control, servers = _restartable(answered)
    session = SessionId.new()
    ask = await control.pending_permission(session)
    form = await control.pending_form(session)

    servers.address_value = AgentServerAddress("http://127.0.0.1:9", "pw", "run-2")

    once = PermissionAnswer.ONCE
    assert not await control.answer_permission(session, "per_1", once, expected=ask)
    assert not await control.answer_form(session, "frm_1", {"k": "v"}, expected=form)
    assert not await control.cancel_form(session, "frm_1", expected=form)
    assert answered == []

    fresh = await control.pending_permission(session)
    assert (fresh.request_id, fresh.payload_digest) == (ask.request_id, ask.payload_digest)
    assert await control.answer_permission(session, "per_1", once, expected=fresh)
    assert answered == ["/api/session/ses_root/permission/per_1/reply"]


async def test_before_its_first_turn_a_session_has_nothing_to_control():
    """OpenCode 2 creates the conversation at the first prompt; until then it answers 404."""
    sent: list[str] = []
    control, _servers = _restartable(sent, held=404)
    session = SessionId.new()

    assert await control.pending_permission(session) is None
    assert await control.pending_form(session) is None
    assert await control.queued(session) == ()
    assert not await control.enqueue(session, "hello", token="t", delivery="queue")
    assert sent == []


# -- is a request waiting that this session's pane may be showing --


def _asking(
    tmp_path,
    *,
    active: object,
    waiting: dict[str, object],
    owners: dict[str, str],
    parents: dict[str, object] | None = None,
):
    """A control over a server with these active conversations and these waiting requests."""
    root = "ses_root"
    recorded = FileConversationOwners(tmp_path)
    for conversation, session in owners.items():
        assert recorded.record(conversation, session)

    async def call(method, path, body):
        assert method == "GET", "a look may not change anything"
        if path == "/api/session/active":
            return 200, {"data": active}
        if path.count("/") == 3:
            found = (parents or {}).get(path.split("/")[3])
            if isinstance(found, int):
                return found, None
            return 200, {"data": {"id": path.split("/")[3], "parentID": found}}
        _, _, _, conversation, kind = path.split("/")
        rows = waiting.get(f"{conversation}/{kind}", [])
        return (rows, None) if isinstance(rows, int) else (200, {"data": rows})

    servers = FakeServers(AgentServerAddress("http://127.0.0.1:9", "pw", "run-1"))
    servers.conversation_value = root
    return OpenCodeControl(
        servers, tmp_path, api_factory=lambda address: OpenCodeApi(address, call=call)
    )


@pytest.mark.parametrize(
    "active,waiting,owners,expected",
    (
        ({}, {}, {}, False),
        ({}, {"ses_root/permission": [{"id": "per_1"}]}, {}, True),
        ({}, {"ses_root/form": [{"id": "frm_1"}]}, {}, True),
        ({}, {"ses_root/permission": 500}, {}, None),
        ({}, {"ses_root/permission": 404}, {}, None),
        ({}, {"ses_root/form": {"not": "a list"}}, {}, None),
        ([], {}, {}, None),
        # A conversation nobody manages may be the one this pane was moved to, or its subagent.
        ({"ses_x": {}}, {"ses_x/permission": [{"id": "per_2"}]}, {}, None),
        ({"ses_x": {}}, {"ses_x/permission": 500}, {}, None),
        ({"ses_x": {}}, {}, {}, False),
        # Another managed session shows its own.
        ({"ses_x": {}}, {"ses_x/permission": [{"id": "per_2"}]}, {"ses_x": "other"}, False),
    ),
)
async def test_whether_a_request_waits_that_the_pane_may_be_showing(
    tmp_path, active, waiting, owners, expected
) -> None:
    control = _asking(tmp_path, active=active, waiting=waiting, owners=owners)

    assert await control.asking(SessionId.new()) is expected


@pytest.mark.parametrize(
    "parents,waiting,owners,expected",
    (
        # This session's own subagent, also one level further down.
        ({"ses_x": "ses_root"}, {"ses_x/permission": [{"id": "per_2"}]}, {}, True),
        ({"ses_x": "ses_y", "ses_y": "ses_root"}, {"ses_x/form": [{"id": "f"}]}, {}, True),
        ({"ses_x": "ses_root"}, {"ses_x/permission": 500}, {}, None),
        ({"ses_x": "ses_root"}, {}, {}, False),
        # Another session's subagent is drawn in that session's pane.
        ({"ses_x": "ses_y"}, {"ses_x/permission": [{"id": "p"}]}, {"ses_y": "other"}, False),
        # One whose parent cannot be read may be anybody's.
        ({"ses_x": 500}, {"ses_x/permission": [{"id": "per_2"}]}, {}, None),
    ),
)
async def test_whose_subagent_waits_decides_whether_this_pane_shows_it(
    tmp_path, parents, waiting, owners, expected
) -> None:
    control = _asking(
        tmp_path, active={"ses_x": {}}, waiting=waiting, owners=owners, parents=parents
    )

    assert await control.asking(SessionId.new()) is expected


@pytest.mark.parametrize(
    "active,parents,expected",
    (
        ({}, {}, False),
        ({"ses_root": {"type": "running"}}, {}, True),
        ({"ses_x": {"type": "running"}}, {"ses_x": "ses_root"}, True),
        ({"ses_x": {"type": "running"}}, {"ses_x": "ses_y", "ses_y": "ses_root"}, True),
        ({"ses_x": {"type": "running"}}, {"ses_x": None}, False),
        ({"ses_x": {"type": "running"}}, {"ses_x": 404}, None),
        ({"ses_x": {"type": "running"}}, {"ses_x": "ses_x"}, None),
        ([], {}, None),
    ),
)
async def test_a_session_is_at_work_while_only_its_subagent_runs(
    tmp_path, active, parents, expected
) -> None:
    """The parent leaves the active map while its subagent works on."""
    control = _asking(tmp_path, active=active, waiting={}, owners={}, parents=parents)

    assert await control.at_work(SessionId.new()) is expected


def _family_call(active, parents, wake=None):
    """A fake OpenCode transport: active map, parent links, and interrupt replies."""
    active_map = {conversation: None for conversation in active}
    calls: list[tuple[str, str, object]] = []

    async def call(method: str, path: str, body: Mapping[str, object] | None):
        calls.append((method, path, body))
        if method == "GET" and path == "/api/session/active":
            return 200, {"data": {one: {"type": "running"} for one in active_map}}
        if method == "GET" and path.startswith("/api/session/") and path.count("/") == 3:
            conversation = path.rsplit("/", 1)[1]
            answer = parents.get(conversation, "missing")
            if answer == 404:
                return 404, {"_tag": "NotFound"}
            return 200, {"data": {"id": conversation, "parentID": answer}}
        if method == "POST" and path.endswith("/interrupt"):
            conversation = path.split("/")[3]
            confirmed = conversation in active_map
            active_map.pop(conversation, None)
            for woken in (wake or {}).get(conversation, ()):
                active_map.setdefault(woken, None)
            return 200, {"interrupted": confirmed}
        return 204, None

    return call, calls


def _family_control(address: AgentServerAddress, call) -> OpenCodeControl:
    return OpenCodeControl(
        servers=FakeServers(address),
        api_factory=lambda value: OpenCodeApi(value, call=call),
    )


@pytest.mark.parametrize("shared", [False, True], ids=("private", "shared"))
def test_interrupt_all_ends_the_session_and_every_descendant_once(shared, monkeypatch) -> None:
    """A family is the conversation and its parentID descendants, never a folder sibling."""
    from remote_agents.adapters.agents.opencode import api as api_module
    from remote_agents.domain.profiles import opencode_session_id

    monkeypatch.setattr(api_module, "QUIET_SECONDS", 0.01)
    session = SessionId.new()
    parent = opencode_session_id(str(session))
    child, grandchild, sibling = "ses_child", "ses_grandchild", "ses_sibling"
    active = [parent, child, grandchild, sibling]
    parents = {
        parent: None,
        child: parent,
        grandchild: child,
        sibling: None,
    }
    call, calls = _family_call(active, parents)
    address = AgentServerAddress("http://127.0.0.1:9", "pw", shared=shared)
    control = _family_control(address, call)

    assert control.interrupts_subagents is True
    assert asyncio.run(control.interrupt_all(session)) == 3

    interrupts = sorted(path for method, path, _body in calls if method == "POST")
    assert interrupts == sorted(
        [
            f"/api/session/{parent}/interrupt",
            f"/api/session/{child}/interrupt",
            f"/api/session/{grandchild}/interrupt",
        ]
    )
    assert f"/api/session/{sibling}/interrupt" not in interrupts


def test_interrupt_all_counts_a_woken_parent_once(monkeypatch) -> None:
    """Ending a child wakes its idle parent; the parent is ended too and counted once."""
    from remote_agents.adapters.agents.opencode import api as api_module
    from remote_agents.domain.profiles import opencode_session_id

    monkeypatch.setattr(api_module, "QUIET_SECONDS", 0.01)
    monkeypatch.setattr(api_module, "INTERRUPT_AGAIN_SECONDS", 0.01)
    session = SessionId.new()
    parent = opencode_session_id(str(session))
    child = "ses_child"
    call, calls = _family_call([child], {parent: None, child: parent}, wake={child: [parent]})
    address = AgentServerAddress("http://127.0.0.1:9", "pw")
    control = _family_control(address, call)

    assert asyncio.run(control.interrupt_all(session)) == 2
    interrupts = [path for method, path, _body in calls if method == "POST"]
    assert interrupts == [
        f"/api/session/{child}/interrupt",
        f"/api/session/{parent}/interrupt",
    ]


def test_interrupt_all_is_not_confirmed_when_the_family_cannot_be_read(monkeypatch) -> None:
    from remote_agents.adapters.agents.opencode import api as api_module

    monkeypatch.setattr(api_module, "END_TURN_SECONDS", 0.02)
    monkeypatch.setattr(api_module, "QUIET_SECONDS", 0.01)

    async def call(method: str, path: str, body: Mapping[str, object] | None):
        if method == "GET" and path == "/api/session/active":
            return 500, None
        return 204, None

    address = AgentServerAddress("http://127.0.0.1:9", "pw")
    control = _family_control(address, call)
    assert asyncio.run(control.interrupt_all(SessionId.new())) is None
    assert asyncio.run(_control(address=None).interrupt_all(SessionId.new())) is None


def test_interrupt_all_is_not_confirmed_when_seen_work_did_not_answer(monkeypatch) -> None:
    """Work was seen, its interrupt was refused, then the map read empty: not "nothing ran"."""
    from remote_agents.adapters.agents.opencode import api as api_module
    from remote_agents.domain.profiles import opencode_session_id

    monkeypatch.setattr(api_module, "QUIET_SECONDS", 0.01)
    monkeypatch.setattr(api_module, "INTERRUPT_AGAIN_SECONDS", 0.01)
    session = SessionId.new()
    parent = opencode_session_id(str(session))
    child = "ses_child"
    active = {child: {"type": "running"}}

    async def call(method: str, path: str, body: Mapping[str, object] | None):
        if method == "GET" and path == "/api/session/active":
            return 200, {"data": active}
        if method == "GET" and path == f"/api/session/{child}":
            return 200, {"data": {"id": child, "parentID": parent}}
        if method == "POST" and path.endswith("/interrupt"):
            active.clear()  # the work ended between the active-map read and the POST
            return 200, {"interrupted": False}
        return 204, None

    address = AgentServerAddress("http://127.0.0.1:9", "pw")
    control = _family_control(address, call)
    assert asyncio.run(control.interrupt_all(session)) is None


@pytest.mark.parametrize("lost", (None, "session", "form", "all"))
async def test_a_lost_request_is_not_the_end_of_a_form_that_was_shown(tmp_path, lost) -> None:
    """Through the rule the surfaces read by: a server that did not answer once has not said that
    nothing waits, and one that says so has."""
    from ask_rule import AGENT, AskStore

    from remote_agents.application.ask_answers import AskAnswering
    from remote_agents.application.reconcile import SessionLocks

    session = SessionId.new()
    root = f"/api/session/ses_{session.value.hex}"
    form = {"id": "frm_1", "fields": [{"key": "q", "type": "string", "options": [{"value": "a"}]}]}
    waits, failing = [form], set()

    async def call(_method, path, _body):
        if "all" in failing or path in failing:
            failing.discard(path)
            return 0, None
        if path == f"{root}/form":
            return 200, {"data": list(waits)}
        if path == root:
            return 200, {"id": root}
        return 200, {"data": {} if path.endswith("/active") else []}

    control = OpenCodeControl(
        servers=FakeServers(AgentServerAddress("http://127.0.0.1:9", "pw")),
        activity_directory=tmp_path,
        api_factory=lambda address: OpenCodeApi(address, call=call),
    )
    rule = AskAnswering(AskStore(), SessionLocks(), {AGENT: control}, {})
    if lost is not None:
        failing.add({"session": root, "form": f"{root}/form", "all": "all"}[lost])
    read = await rule.look_for_form(session)
    assert read.readable == (lost != "all")
    assert (read.question is not None) == (lost != "all")

    failing.clear()
    waits.clear()
    over = await rule.look_for_form(session)
    assert over.readable and over.question is None
