"""The provider's queue: listed per session, cancelled only when observed, replaced in two steps.

The claims these cases pin are the ones a queue can get wrong while looking right: a cancel
that deletes an item the owner never saw, a replacement that sends twice, a partial
replacement reported as a success, and one session's cancel reaching another session's inbox.
Each test says how many provider calls went out, because "nothing was sent" is the assertion.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from remote_agents.adapters.tmux.fake import FakeTerminal
from remote_agents.application.services import SessionService
from remote_agents.application.session_queue import (
    QUEUE_DELIVERY,
    STEER_DELIVERY,
    QueueEntry,
    QueueMutation,
    QueueReceipt,
    queue_sentence,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import QueuedItem

PROFILE = ProfileId("opencode")


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        PROFILE,
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


class _Store:
    def __init__(self, *records: SessionRecord) -> None:
        self.records = {record.session_id: record for record in records}

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self.records.get(session_id)

    async def list(self) -> tuple[SessionRecord, ...]:
        return tuple(self.records.values())

    async def save(self, item: SessionRecord) -> None:
        self.records[item.session_id] = item


class _Control:
    """One provider's inbox, in memory, counting every call it is asked to make."""

    def __init__(self, items: dict[SessionId, list[QueuedItem]] | None = None) -> None:
        self.items = {key: list(value) for key, value in (items or {}).items()}
        self.reads = 0
        self.cancels: list[tuple[SessionId, str]] = []
        self.enqueues: list[tuple[SessionId, str, str, str]] = []
        self.unreadable = False
        self.cancel_answer = True
        self.enqueue_answer = True
        self.cancel_raises: Exception | None = None
        self.enqueue_raises: Exception | None = None
        #: What a cancel does to the provider's own list: remove, or leave it (a lie the test
        #: uses to prove removal is confirmed by a read rather than trusted from the answer).
        self.cancel_removes = True
        #: What an enqueue appends, so a replacement can be observed afterwards.
        self.enqueue_delivery = QUEUE_DELIVERY

    #: Whether a turn is running. Replacement requires "no", because a removal while a turn
    #: runs cannot be told apart from a delivery.
    working_value: bool | None = False

    async def working(self, _session_id):
        return self.working_value

    async def interrupt(self, _session_id):
        return True

    async def pending_permission(self, _session_id):
        return None

    async def pending_form(self, _session_id):
        return None

    async def queued(self, session_id):
        self.reads += 1
        if self.unreadable:
            raise RuntimeError("inbox unreadable")
        return tuple(self.items.get(session_id, ()))

    async def cancel_queued(self, session_id, item_id):
        self.cancels.append((session_id, item_id))
        if self.cancel_raises is not None:
            raise self.cancel_raises
        if self.cancel_answer and self.cancel_removes:
            self.items[session_id] = [
                item for item in self.items.get(session_id, ()) if item.item_id != item_id
            ]
        return self.cancel_answer

    async def enqueue(self, session_id, text, *, token, delivery):
        self.enqueues.append((session_id, text, token, delivery))
        if self.enqueue_raises is not None:
            raise self.enqueue_raises
        if self.enqueue_answer:
            self.items.setdefault(session_id, []).append(
                QueuedItem(item_id=token, delivery=self.enqueue_delivery, text=text)
            )
        return self.enqueue_answer


def _service(store: _Store, control: _Control) -> SessionService:
    return SessionService(
        store,  # type: ignore[arg-type]
        FakeTerminal(),
        control={PROFILE: control},  # type: ignore[arg-type]
    )


def _item(text: str = "first message", *, item_id: str = "in_1", delivery=QUEUE_DELIVERY):
    return QueuedItem(item_id=item_id, delivery=delivery, text=text)


def _entry(item: QueuedItem) -> QueueEntry:
    return QueueEntry(item_id=item.item_id, delivery=item.delivery, text=item.text)


def _one(record: SessionRecord, *items: QueuedItem) -> tuple[_Store, _Control]:
    control = _Control({record.session_id: list(items)})
    return _Store(record), control


def test_the_provider_queue_is_listed_per_session() -> None:
    first, second = _record(), _record()
    store = _Store(first, second)
    control = _Control(
        {
            first.session_id: [_item("one")],
            second.session_id: [_item("two", item_id="in_2")],
        }
    )
    service = _service(store, control)

    assert [entry.text for entry in asyncio.run(service.queued(first.session_id)) or ()] == ["one"]
    assert [entry.text for entry in asyncio.run(service.queued(second.session_id)) or ()] == ["two"]


def test_a_stopped_session_has_no_queue_and_a_pane_only_agent_has_none() -> None:
    stopped = replace(_record(), state=SessionState.PRESERVED)
    store, control = _one(stopped, _item())
    assert asyncio.run(_service(store, control).queued(stopped.session_id)) == ()
    assert control.reads == 0

    running = _record()
    pane_only = SessionService(_Store(running), FakeTerminal())
    assert asyncio.run(pane_only.queued(running.session_id)) is None


def test_cancelling_an_observed_item_removes_exactly_that_item() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)
    service = _service(store, control)

    receipt = asyncio.run(service.cancel_queued(record.session_id, _entry(item)))

    assert receipt.mutation is QueueMutation.CANCELLED
    assert control.cancels == [(record.session_id, "in_1")]


def test_an_item_delivered_between_the_render_and_the_press_is_not_deleted() -> None:
    record = _record()
    item = _item()
    store, control = _one(record)
    control.items[record.session_id] = []  # the turn ended and the agent took it

    receipt = asyncio.run(_service(store, control).cancel_queued(record.session_id, _entry(item)))

    assert receipt.mutation is QueueMutation.GONE
    assert control.cancels == [], "nothing may be deleted that was not listed"


def test_an_item_whose_text_changed_is_not_deleted() -> None:
    record = _record()
    shown = _item("what the owner read")
    store, control = _one(record, _item("something else"))
    control.items[record.session_id][0] = replace(
        control.items[record.session_id][0], item_id=shown.item_id
    )

    receipt = asyncio.run(_service(store, control).cancel_queued(record.session_id, _entry(shown)))

    assert receipt.mutation is QueueMutation.CHANGED
    assert control.cancels == []


def test_an_unreadable_queue_cancels_nothing() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)
    control.unreadable = True

    receipt = asyncio.run(_service(store, control).cancel_queued(record.session_id, _entry(item)))

    assert receipt.mutation is QueueMutation.UNKNOWN
    assert control.cancels == []


def test_one_sessions_cancel_never_touches_another_sessions_inbox() -> None:
    first, second = _record(), _record()
    mine, theirs = _item("mine"), _item("theirs", item_id="in_2")
    store = _Store(first, second)
    control = _Control({first.session_id: [mine], second.session_id: [theirs]})

    asyncio.run(_service(store, control).cancel_queued(first.session_id, _entry(mine)))

    assert control.cancels == [(first.session_id, "in_1")]
    assert [item.text for item in control.items[second.session_id]] == ["theirs"]


def test_a_replacement_is_withheld_while_a_turn_is_running() -> None:
    """A delivery cannot be told from a cancel, so nothing is removed while work runs."""
    record = _record()
    item = _item()
    for working in (True, None):
        store, control = _one(record, item)
        control.working_value = working

        receipt = asyncio.run(
            _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
        )

        assert receipt.mutation is QueueMutation.NOT_ATTEMPTED
        assert "could not be told" in (receipt.reason or "")
        assert control.cancels == [], "the old message is still queued"
        assert control.enqueues == []
        assert [entry.text for entry in control.items[record.session_id]] == ["first message"]


def test_a_cancel_is_still_available_while_a_turn_runs() -> None:
    """Cancelling is honest under ambiguity: "gone" is reported either way, nothing is sent."""
    record = _record()
    item = _item()
    store, control = _one(record, item)
    control.working_value = True

    receipt = asyncio.run(_service(store, control).cancel_queued(record.session_id, _entry(item)))

    assert receipt.mutation is QueueMutation.CANCELLED
    assert control.cancels == [(record.session_id, "in_1")]


def test_replacing_removes_the_old_item_then_holds_the_new_one_once() -> None:
    record = _record()
    item = _item("old text")
    store, control = _one(record, item)

    receipt = asyncio.run(
        _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
    )

    assert receipt.mutation is QueueMutation.REPLACED
    assert control.cancels == [(record.session_id, "in_1")]
    assert [(text, delivery) for _sid, text, _id, delivery in control.enqueues] == [
        ("new text", QUEUE_DELIVERY)
    ]
    assert [entry.text for entry in control.items[record.session_id]] == ["new text"]


def test_a_replacement_with_nothing_to_say_is_refused_before_anything_is_removed() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)

    for text in ("   ", "! rm -rf /tmp/x"):
        receipt = asyncio.run(
            _service(store, control).replace_queued(record.session_id, _entry(item), text)
        )
        assert receipt.mutation is QueueMutation.REFUSED
        assert receipt.reason

    assert control.cancels == [], "a refused replacement must not cost the waiting message"
    assert control.enqueues == []


def test_a_steer_item_is_not_replaced() -> None:
    record = _record()
    item = _item(delivery=STEER_DELIVERY)
    store, control = _one(record, item)

    receipt = asyncio.run(
        _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
    )

    assert receipt.mutation is QueueMutation.NOT_ATTEMPTED
    assert control.cancels == []
    assert control.enqueues == []


def test_a_provider_without_affirmative_cancel_withholds_replacement_and_keeps_text() -> None:
    record = _record()
    item = _item("old text")
    store, control = _one(record, item)
    control.affirmative_cancellation = False

    receipt = asyncio.run(
        _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
    )

    assert receipt.mutation is QueueMutation.UNCERTAIN
    assert "withheld" in (receipt.reason or "")
    assert "Your text is kept" in (receipt.reason or "")
    assert control.cancels == [] and control.enqueues == []
    assert [entry.text for entry in control.items[record.session_id]] == ["old text"]
    said = queue_sentence(receipt)
    assert "could not be confirmed" in said and "Replaced" not in said


def test_a_provider_without_affirmative_cancel_reports_cancel_uncertain() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)
    control.affirmative_cancellation = False

    receipt = asyncio.run(_service(store, control).cancel_queued(record.session_id, _entry(item)))

    assert receipt.mutation is QueueMutation.UNCERTAIN
    assert control.cancels == [(record.session_id, "in_1")]
    said = queue_sentence(receipt)
    assert "could not be confirmed" in said and "Cancelled" not in said


def test_a_removal_that_is_not_confirmed_sends_no_replacement() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)
    control.cancel_removes = False  # the provider said yes and left it in the queue

    receipt = asyncio.run(
        _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
    )

    assert receipt.mutation is QueueMutation.NOT_ATTEMPTED
    assert control.enqueues == [], "the replacement waits until the removal is confirmed"


def test_a_removal_then_a_refused_enqueue_reports_both_halves() -> None:
    record = _record()
    item = _item()
    store, control = _one(record, item)
    control.enqueue_answer = False

    receipt = asyncio.run(
        _service(store, control).replace_queued(record.session_id, _entry(item), "new text")
    )

    assert receipt.mutation is QueueMutation.REMOVED_NOT_REPLACED
    assert control.cancels == [(record.session_id, "in_1")]
    assert len(control.enqueues) == 1
    said = queue_sentence(receipt)
    assert "removed" in said and "not sent" in said


def test_a_second_replacement_of_an_item_already_replaced_sends_nothing() -> None:
    record = _record()
    item = _item("old text")
    store, control = _one(record, item)
    service = _service(store, control)

    first = asyncio.run(service.replace_queued(record.session_id, _entry(item), "new text"))
    second = asyncio.run(service.replace_queued(record.session_id, _entry(item), "new text"))

    assert first.mutation is QueueMutation.REPLACED
    assert second.mutation is QueueMutation.GONE
    assert len(control.enqueues) == 1, "a repeated press must not add a second prompt"


@pytest.mark.parametrize(
    "mutation",
    [
        QueueMutation.CANCELLED,
        QueueMutation.REPLACED,
        QueueMutation.GONE,
        QueueMutation.CHANGED,
        QueueMutation.UNKNOWN,
        QueueMutation.UNAVAILABLE,
        QueueMutation.NOT_ATTEMPTED,
        QueueMutation.UNCERTAIN,
        QueueMutation.REMOVED_NOT_REPLACED,
        QueueMutation.REFUSED,
    ],
)
def test_every_outcome_has_a_sentence(mutation: QueueMutation) -> None:
    said = queue_sentence(QueueReceipt(mutation))
    assert said.endswith("."), said


def test_a_receipt_with_a_reason_says_both() -> None:
    said = queue_sentence(QueueReceipt(QueueMutation.REFUSED, "there was nothing to send"))
    assert "nothing to send" in said


def test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard() -> None:
    """Task 3.5's exception: no command route is measured, so none is used from here.

    The guarded paste refuses a `/` command only when the agent declares no command menu, and
    an enqueue is not a paste -- the text arrives as a prompt inside the turn. Until
    `GET /api/command` and `POST /api/session/{id}/command` are measured, a slash line is
    refused here rather than delivered with a meaning nobody read.
    """
    import asyncio

    record = _record()
    item = _item()
    store, control = _one(record, item)
    service = _service(store, control)

    for text in ("/compact", "/model fast", "  /help"):
        receipt = asyncio.run(service.replace_queued(record.session_id, _entry(item), text))
        assert receipt.mutation is QueueMutation.REFUSED, text
        assert "not" in (receipt.reason or "") and "qualified" in (receipt.reason or "")

    assert control.cancels == [], "the waiting message is untouched by a refused replacement"
    assert control.enqueues == []


def test_a_slash_that_is_not_at_the_start_is_ordinary_text() -> None:
    import asyncio

    record = _record()
    item = _item()
    store, control = _one(record, item)

    receipt = asyncio.run(
        _service(store, control).replace_queued(
            record.session_id, _entry(item), "use /compact next time"
        )
    )

    assert receipt.mutation is QueueMutation.REPLACED


async def test_failed_cancel_does_not_claim_delivery_or_removal():
    record, item = _record(), _item()
    store, control = _one(record, item)
    control.affirmative_cancellation = False
    control.cancel_answer = False
    receipt = await _service(store, control).cancel_queued(record.session_id, _entry(item))
    assert receipt.mutation is QueueMutation.UNCERTAIN
    assert control.items[record.session_id] == [item]


async def test_approval_claim_binds_generation_state_and_all_sibling_choices():
    from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer

    r = _record()
    store, control = _one(r)
    claims = set()

    async def claim(key):
        if key in claims:
            return False
        claims.add(key)
        return True

    store.claim_idempotency_key = claim
    expected = PendingPermission(
        "per_A", "shell", ("echo example",), ("echo *",), generation="gen1"
    )
    writes = []

    async def answer(*args, expected):
        writes.append((args, expected))
        return True

    control.answer_permission = answer
    control.pending_permission = lambda _: asyncio.sleep(0, result=expected)
    service = _service(store, control)

    async def decide(request, decision=PermissionAnswer.ONCE):
        return await service.answer_permission(
            r.session_id, request.request_id, decision, expected=request
        )

    assert not await decide(replace(expected, generation="gen2"))
    assert not await decide(replace(expected, request_id="per_B"))
    await store.save(replace(r, state=SessionState.ENDED))
    assert not await decide(expected)
    assert not writes and not claims
    await store.save(r)
    results = await asyncio.gather(decide(expected), decide(expected, PermissionAnswer.REJECT))
    assert sorted(results) == [False, True] and len(writes) == 1
    assert all("per_A" not in key and "echo" not in key for key in claims)


async def test_uncertain_delete_checks_current_presence_and_never_retries():
    record, item = _record(), _item()
    for answer, failure, phrase in (
        (False, None, "refused"),
        (None, None, "no reliable reply"),
        (True, None, "no longer listed"),
        (False, TimeoutError(), "no reliable reply"),
    ):
        store, control = _one(record, item)
        control.affirmative_cancellation = False
        control.cancel_answer = answer
        control.cancel_raises = failure
        receipt = await _service(store, control).cancel_queued(record.session_id, _entry(item))
        assert receipt.mutation is QueueMutation.UNCERTAIN and phrase in receipt.reason.lower()
        assert control.reads == 2 and len(control.cancels) == 1 and not control.enqueues
        if not answer:
            assert "still listed" in receipt.reason
