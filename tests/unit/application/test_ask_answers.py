"""The one rule for answering a permission ask, whichever agent asked (Task 2.1)."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest
from ask_rule import AGENT, AskStore, ask_rule

from remote_agents.application.ask_answers import (
    AskAnswering,
    AskOutcome,
    AskReading,
    can_be_answered_here,
)
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    SessionId,
    SessionState,
)
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
    Touch,
    TouchKind,
)
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable

SESSION = SessionId(UUID(int=1))
ASK = PendingPermission("r1", "Bash", ("cp a b",), generation="g1", payload_digest="d1")


class _Agent:
    """An agent whose one ask can be moved, lost or refused under the caller."""

    def __init__(self, pending=ASK, *, takes=AskDelivery.TAKEN, settles=True) -> None:
        self.pending = pending
        self.takes = takes
        self.settles = settles
        self.unreadable = False
        self.sent: list[tuple[str, PermissionAnswer]] = []

    async def pending_permission(self, _session_id):
        if self.unreadable:
            raise AskUnreadable("no daemon")
        return self.pending

    async def answer_permission(self, _session_id, request_id, answer, *, expected):
        self.sent.append((request_id, answer))
        if self.settles:
            self.pending = None
        return self.takes


@pytest.mark.parametrize("answer", (PermissionAnswer.ONCE, PermissionAnswer.REJECT))
async def test_an_answer_reaches_the_ask_that_was_shown(answer) -> None:
    agent = _Agent()
    assert await ask_rule(agent).answer(SESSION, ASK, answer) is AskOutcome.ANSWERED
    assert agent.sent == [("r1", answer)]


async def test_an_agent_that_declares_nothing_is_offered_nothing() -> None:
    rule = ask_rule(None)
    assert await rule.read(SESSION) == AskReading(None)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE


async def test_a_session_that_is_not_running_is_asked_nothing() -> None:
    agent = _Agent()
    rule = ask_rule(agent, AskStore(SessionState.PRESERVED))
    assert (await rule.read(SESSION)).pending is None
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    assert not agent.sent


@pytest.mark.parametrize(
    "now",
    (
        None,
        replace(ASK, request_id="r2"),
        replace(ASK, resources=("rm -r b",)),
        replace(ASK, generation="g2"),
        replace(ASK, payload_digest="d2"),
    ),
    ids=("gone", "another-ask", "another-command", "another-run", "another-payload"),
)
async def test_a_stale_ask_sends_nothing(now) -> None:
    agent = _Agent(now)
    assert await ask_rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    assert not agent.sent


async def test_a_repeat_is_dropped_and_never_reaches_the_agent_twice() -> None:
    agent = _Agent(takes=AskDelivery.UNCONFIRMED, settles=False)
    rule = ask_rule(agent)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.UNCONFIRMED
    assert await rule.answer(SESSION, ASK, PermissionAnswer.REJECT) is AskOutcome.REPEATED
    assert agent.sent == [("r1", PermissionAnswer.ONCE)]


async def test_an_answer_never_sent_because_the_pane_settled_the_ask_says_gone() -> None:
    agent = _Agent(takes=AskDelivery.NOT_SENT, settles=True)
    assert await ask_rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE


@pytest.mark.parametrize("lost", (AskDelivery.UNCONFIRMED, False), ids=("agent", "server"))
async def test_a_lost_reply_is_never_told_as_nothing_sent(lost) -> None:
    """The agent may have taken it: the ask is gone, and what became of it is not known."""
    agent = _Agent(takes=lost, settles=True)
    outcome = await ask_rule(agent).answer(SESSION, ASK, PermissionAnswer.ONCE)
    assert outcome is AskOutcome.UNCONFIRMED


@pytest.mark.parametrize("raises", (True, False), ids=("unreachable", "refused"))
async def test_the_one_try_that_never_left_says_so_and_is_not_repeated(raises) -> None:
    class Away(_Agent):
        async def answer_permission(self, *_args, **_kwargs):
            if raises:
                raise AskUnreadable("gone since")
            return AskDelivery.NOT_SENT

    rule = ask_rule(Away())
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.NOT_SENT
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.REPEATED


async def test_a_claim_that_cannot_be_written_sends_nothing() -> None:
    class Locked(AskStore):
        async def claim_idempotency_key(self, key):
            raise RuntimeError("database is locked")

    agent = _Agent()
    outcome = await ask_rule(agent, Locked()).answer(SESSION, ASK, PermissionAnswer.ONCE)
    assert outcome is AskOutcome.UNREACHABLE and not agent.sent


async def test_an_agent_that_cannot_be_reached_is_not_an_ask_that_is_gone() -> None:
    agent = _Agent()
    agent.unreadable = True
    rule = ask_rule(agent)
    assert await rule.read(SESSION) == AskReading(None, readable=False)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.UNREACHABLE
    agent.unreadable = False
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.ANSWERED


@pytest.mark.parametrize(
    "ask",
    (
        replace(ASK, resources=("x" * 1501,)),
        replace(ASK, resources=("cp a\x1b[2K b",)),
        replace(ASK, resources=()),
        replace(ASK, generation=""),
        replace(ASK, touches=(Touch(TouchKind.WRITE, "/etc/\u202egnp"),)),
    ),
    ids=("too-long", "hidden-bytes", "nothing-shown", "no-identity", "hidden-in-a-name"),
)
async def test_an_ask_that_cannot_be_shown_whole_is_never_answered(ask) -> None:
    agent = _Agent(ask)
    assert await ask_rule(agent).answer(SESSION, ask, PermissionAnswer.ONCE) is AskOutcome.REFUSED
    assert not agent.sent


async def test_always_needs_the_rule_it_would_save_to_be_shown() -> None:
    agent = _Agent()
    outcome = await ask_rule(agent).answer(SESSION, ASK, PermissionAnswer.ALWAYS)
    assert outcome is AskOutcome.REFUSED and not agent.sent


async def test_a_crash_while_answering_is_never_reported_as_answered() -> None:
    class Crashing(_Agent):
        async def answer_permission(self, *_args, **_kwargs):
            raise RuntimeError("lost")

    assert (
        await ask_rule(Crashing()).answer(SESSION, ASK, PermissionAnswer.ONCE)
        is AskOutcome.UNCONFIRMED
    )


async def test_a_server_control_answers_through_the_sameask_rule() -> None:
    """OpenCode's control: it says None for "nothing" and for "unreadable", and `asking` tells."""

    class Control(_Agent):
        said: bool | None = False

        async def asking(self, _session_id):
            return self.said

    control = Control(takes=True)
    rule = AskAnswering(AskStore(), SessionLocks(), {AGENT: control}, {})
    assert await rule.read(SESSION) == AskReading(ASK)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.REJECT) is AskOutcome.ANSWERED
    assert await rule.read(SESSION) == AskReading(None)
    control.said = True  # a form, or a subagent's ask: this one is gone all the same
    assert await rule.read(SESSION) == AskReading(None)
    assert await rule.answer(SESSION, ASK, PermissionAnswer.ONCE) is AskOutcome.GONE
    control.said = None
    assert await rule.read(SESSION) == AskReading(None, readable=False)


# --- a question of the agent's own ----------------------------------------------------------

FORM = PendingForm(
    "f1",
    "Question",
    (
        FormField("q", "string", options=(FormOption("a", "A"),), custom=True),
        FormField("r", "string", options=(FormOption("b", "B"),)),
    ),
    generation="g1",
    payload_digest="d1",
)
GIVEN = {"q": "a", "r": "b"}


class _Wondering:
    """An agent with no `AgentControl` that waits on a form."""

    def __init__(self, form=FORM, *, takes=AskDelivery.TAKEN, settles=True) -> None:
        self.form, self.takes, self.settles = form, takes, settles
        self.unreadable = False
        self.sent: list[tuple[str, dict[str, str] | None]] = []

    async def pending_form(self, _session_id):
        if self.unreadable:
            raise AskUnreadable("no daemon")
        return self.form

    async def answer_form(self, _session_id, form_id, answer, *, expected):
        self.sent.append((form_id, answer))
        if self.settles:
            self.form = None
        return self.takes


@pytest.mark.parametrize("answer", (GIVEN, GIVEN | {"q": "my own words"}, None))
async def test_a_form_is_answered_through_the_port_once(answer) -> None:
    agent = _Wondering(settles=False)
    rule = ask_rule(agent)
    assert await rule.read_form(SESSION) == FORM
    assert await rule.answer_form(SESSION, FORM, answer) is AskOutcome.ANSWERED
    assert await rule.answer_form(SESSION, FORM, GIVEN) is AskOutcome.REPEATED
    assert agent.sent == [("f1", answer)]


@pytest.mark.parametrize("now", (None, replace(FORM, payload_digest="d2")), ids=("gone", "changed"))
async def test_a_form_that_is_over_or_changed_sends_nothing(now) -> None:
    agent = _Wondering(now)
    assert await ask_rule(agent).answer_form(SESSION, FORM, GIVEN) is AskOutcome.GONE
    assert not agent.sent


@pytest.mark.parametrize(
    ("form", "answer"),
    (
        (FORM, {"q": "a"}),
        (FORM, GIVEN | {"s": "x"}),
        (FORM, GIVEN | {"r": "my own words"}),
        (FORM, GIVEN | {"q": " "}),
        (FORM, GIVEN | {"q": "x" * 1001}),
        (replace(FORM, generation=""), GIVEN),
        (replace(FORM, fields=(replace(FORM.fields[0], multiple=True),)), {"q": "a"}),
    ),
    ids=("part", "more", "no-typing", "blank", "too-long", "no-identity", "several-values"),
)
async def test_an_answer_the_form_does_not_take_is_refused(form, answer) -> None:
    agent = _Wondering(form)
    assert await ask_rule(agent).answer_form(SESSION, form, answer) is AskOutcome.REFUSED
    assert not agent.sent


@pytest.mark.parametrize(
    ("takes", "settles", "outcome"),
    (
        (AskDelivery.NOT_SENT, True, AskOutcome.GONE),
        (AskDelivery.NOT_SENT, False, AskOutcome.NOT_SENT),
        (AskDelivery.UNCONFIRMED, True, AskOutcome.UNCONFIRMED),
    ),
)
async def test_what_became_of_a_forms_answer_is_told_as_it_was(takes, settles, outcome) -> None:
    agent = _Wondering(takes=takes, settles=settles)
    assert await ask_rule(agent).answer_form(SESSION, FORM, GIVEN) is outcome


async def test_a_form_that_cannot_be_read_is_none_and_gets_no_answer() -> None:
    agent = _Wondering()
    agent.unreadable = True
    rule = ask_rule(agent)
    assert await rule.read_form(SESSION) is None
    assert await rule.answer_form(SESSION, FORM, GIVEN) is AskOutcome.UNREACHABLE
    agent.unreadable = False
    assert await rule.answer_form(SESSION, FORM, GIVEN) is AskOutcome.ANSWERED


async def test_a_question_that_could_not_be_read_is_not_one_that_ended() -> None:
    class Both(_Wondering):
        async def pending_permission(self, _session_id):
            return None

    agent = Both()
    rule = ask_rule(agent)
    assert (await rule.look(SESSION)).question == FORM
    agent.unreadable = True
    looked = await rule.look(SESSION)
    assert looked.question is None and not looked.readable
    agent.unreadable, agent.form = False, None
    assert await rule.look(SESSION) == AskReading(None)


@pytest.mark.parametrize(
    ("text", "takes"),
    ((("cp a b",), True), (("x" * 4000,), False), (("cp a\x07b",), False), ((), False)),
    ids=("whole", "too long", "a hidden character", "nothing"),
)
def test_a_helper_is_asked_to_wait_only_for_what_can_be_shown_whole(text, takes) -> None:
    assert can_be_answered_here("Write", text) is takes
