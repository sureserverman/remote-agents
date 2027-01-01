"""The bot's answer to a pending permission request, for a provider whose server can be asked.

A pane-only agent gets no such row: it has no route for an answer from the chat, and the console
answers it in the pane it shows (DEC-047). This file pins the surface: the row appears only
while a request is pending, the command is named, one press answers exactly once, and a press
with nothing pending says so rather than answering the next ask.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from uuid import UUID

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
)

OWNER = 7
CHAT = 11
_SESSION = SessionId(UUID(int=1))


class _Sessions(SessionUseCaseDouble):
    def __init__(
        self,
        record: SessionRecord,
        pending: PendingPermission | None,
        form: PendingForm | None = None,
    ) -> None:
        self.record = record
        self.pending = pending
        self.form = form
        self.answers: list[tuple[str, PermissionAnswer]] = []
        self.form_answers: list[tuple[str, dict[str, str]]] = []
        self.cancelled: list[str] = []

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def pending_permission(self, session_id):
        return self.pending

    async def answer_permission(self, session_id, request_id, answer, *, expected):
        self.answers.append((request_id, answer))
        if self.pending is None:
            return False
        self.pending = None
        return True

    async def pending_form(self, session_id):
        return self.form

    async def answer_form(self, session_id, form_id, answer, *, expected):
        self.form_answers.append((form_id, answer))
        if self.form is None:
            return False
        self.form = None
        return True

    async def cancel_form(self, session_id, form_id, *, expected):
        self.cancelled.append(form_id)
        if self.form is None:
            return False
        self.form = None
        return True


def _record(profile: str = "opencode", state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        _SESSION,
        ProjectId("p" * 24),
        ProfileId(profile),
        SessionDisplayIdentity("Demo", profile.title(), "regular", 1),
        state,
        datetime(2026, 12, 14, tzinfo=UTC),
    )


def _boundary(sessions: _Sessions):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=replace(backend_for(sessions=sessions), sessions=sessions),
        profiles=(
            ProfileAvailability("opencode", True, None),
            ProfileAvailability("codex", True, None),
        ),
    )


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unmarked(unpadded(button.text)) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {label!r} button in {_labels(message)}")


async def _detail(chat: FakeChat, boundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Demo")), None)
    return anchor


def _pending() -> PendingPermission:
    return PendingPermission(
        request_id="per_1",
        action="shell",
        resources=("echo proof",),
        save=("echo *",),
    )


async def test_a_pending_request_offers_its_three_answers_and_names_the_command() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), _pending()))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Allow once" in labels
    assert "Always allow" in labels
    assert "Deny" in labels
    assert "echo proof" in unescape(chat.messages[anchor].text)


async def test_nothing_pending_offers_no_answer_row() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), None))

    anchor = await _detail(chat, boundary)

    assert not any(
        label in {"Allow once", "Always allow", "Deny"} for label in _labels(chat.messages[anchor])
    )


async def test_allow_once_answers_that_request_and_says_so() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Allow once")), None)

    assert sessions.answers == [("per_1", PermissionAnswer.ONCE)]
    assert "Answered: Allow once" in unescape(chat.messages[anchor].text)


async def test_reject_answers_with_the_refusal() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Deny")), None)

    assert sessions.answers == [("per_1", PermissionAnswer.REJECT)]


async def test_a_press_with_nothing_pending_says_so_and_answers_nothing() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Allow once")
    sessions.pending = None

    await boundary.callback(chat.press(token), None)

    assert sessions.answers == []
    said = unescape(chat.messages[anchor].text)
    assert "that request is no longer waiting" in said


def _form() -> PendingForm:
    return PendingForm(
        form_id="frm_1",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                description="Which target should the drill use?",
                options=(FormOption("Local", "Local"), FormOption("Remote", "Remote")),
            ),
        ),
    )


async def test_a_pending_form_offers_its_options_and_names_the_question() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), None, _form()))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Local" in labels and "Remote" in labels
    assert "Dismiss question" in labels
    assert "Which target should the drill use?" in unescape(chat.messages[anchor].text)


async def test_dismissing_a_question_never_shares_a_row_with_an_answer() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    form = _form()
    (field,) = form.fields
    three = replace(field, options=(*field.options, FormOption("Both", "Both")))
    boundary = _boundary(_Sessions(_record(), None, replace(form, fields=(three,))))

    anchor = await _detail(chat, boundary)

    rows = [
        [unpadded(key.text) for key in row]
        for row in chat.messages[anchor].reply_markup.inline_keyboard
    ]
    assert rows[:3] == [["Local", "Remote"], ["Both"], ["✕ Dismiss question"]]


async def test_choosing_an_option_answers_the_form_by_its_field_key() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Remote")), None)

    assert sessions.form_answers == [("frm_1", {"q0": "Remote"})]
    assert "Answered: Remote" in unescape(chat.messages[anchor].text)


async def test_dismissing_settles_the_form_without_an_answer() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Dismiss question")), None)

    assert sessions.cancelled == ["frm_1"]
    assert sessions.form_answers == []


def _two_commands() -> PendingPermission:
    return PendingPermission(
        request_id="per_1",
        action="shell",
        resources=("echo one", "echo two"),
        save=("echo *",),
    )


async def test_the_approval_view_shows_every_command_and_the_grant() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), _two_commands()))

    anchor = await _detail(chat, boundary)

    text = unescape(chat.messages[anchor].text)
    assert "echo one" in text and "echo two" in text
    assert "Always allow would permit" in text and "echo *" in text


async def test_a_request_that_cannot_be_shown_whole_offers_no_answer() -> None:
    """A control character or a very long request cannot be reviewed here, so it is refused."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    huge = PendingPermission(request_id="per_1", action="shell", resources=("x" * 4000,), save=())
    boundary = _boundary(_Sessions(_record(), huge))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert not any(label in {"Allow once", "Always allow", "Deny"} for label in labels)
    assert "Open the pane" in unescape(chat.messages[anchor].text)


async def test_a_replaced_request_is_never_answered_by_the_old_buttons() -> None:
    """The review's first finding: A shown, B pending, Always allow must send nothing."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Always allow")

    sessions.pending = PendingPermission(
        request_id="per_2", action="shell", resources=("echo other",), save=("echo *",)
    )
    await boundary.callback(chat.press(token), None)

    assert sessions.answers == [], "a decision bound to A must not settle B"
    assert "The request changed" in unescape(chat.messages[anchor].text)


async def test_a_reordered_form_option_is_not_answered_by_its_old_index() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Remote")

    sessions.form = PendingForm(
        form_id="frm_1",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                description="Which target should the drill use?",
                options=(FormOption("Remote", "Remote"), FormOption("Local", "Local")),
            ),
        ),
    )
    await boundary.callback(chat.press(token), None)

    assert sessions.form_answers == [], "the value, not the position, is what was agreed"
    assert "changed" in unescape(chat.messages[anchor].text)


def _two_field_form() -> PendingForm:
    return PendingForm(
        form_id="frm_2",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                title="Target",
                options=(FormOption("local", "Local machine"), FormOption("remote", "Remote host")),
            ),
            FormField(
                key="q1",
                type="string",
                title="Mode",
                options=(FormOption("fast", "Fast"), FormOption("safe", "Safe")),
            ),
        ),
    )


async def test_a_multi_field_form_opens_instead_of_settling_its_first_field() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _two_field_form())
    boundary = _boundary(sessions)

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Answer question" in labels
    assert "Local machine" not in labels, "a field the owner has not seen is not a choice"

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    page = unescape(chat.messages[anchor].text)
    assert "Question 1 of 2" in page and "Target" in page
    assert sessions.form_answers == [], "opening a form answers nothing"


async def test_each_field_is_answered_then_reviewed_then_submitted_together() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _two_field_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Local machine")), None)
    assert "Question 2 of 2" in unescape(chat.messages[anchor].text)
    assert sessions.form_answers == [], "nothing is sent until the review is submitted"

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Safe")), None)
    review = unescape(chat.messages[anchor].text)
    assert "Review your answers" in review
    assert "Target:" in review and "Local machine" in review

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)

    assert sessions.form_answers == [("frm_2", {"q0": "local", "q1": "safe"})], (
        "the wire values are sent, not the labels the owner read"
    )


async def test_back_on_the_review_does_not_submit() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _two_field_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Local machine")), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Safe")), None)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Question 2")), None)

    assert sessions.form_answers == []
    assert "Question 2 of 2" in unescape(chat.messages[anchor].text)


async def test_a_field_that_needs_typing_is_answered_in_the_pane() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    form = PendingForm(
        form_id="frm_3",
        title="Questions",
        fields=(FormField(key="q0", type="string", description="Name the release"),),
    )
    boundary = _boundary(_Sessions(_record(), None, form))

    anchor = await _detail(chat, boundary)

    assert "Answer question" not in _labels(chat.messages[anchor])
    assert "only be answered in its pane" in unescape(chat.messages[anchor].text)
    # A button drawn by an earlier version still says why.
    page = await boundary.sessions._form_open(str(_SESSION))
    assert "answer it in the pane" in unescape(page.text)


def _custom_form() -> PendingForm:
    """The measured shape: one field with options *and* the provider's typed route."""
    return PendingForm(
        form_id="frm_custom",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                title="Target",
                description="Which target should the drill use?",
                options=(
                    FormOption("local", "Local machine", "this host only"),
                    FormOption("remote", "Remote host"),
                ),
                custom=True,
            ),
        ),
    )


async def test_a_custom_field_opens_the_form_rather_than_settling_inline() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), None, _custom_form()))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Answer question" in labels
    assert "Local machine" not in labels, "the inline row would decide the typed route away"

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    labels = _labels(chat.messages[anchor])
    assert "Type your own answer" in labels
    assert any(label.startswith("Local machine") for label in labels)


async def test_an_option_description_is_shown_beside_its_choice() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), None, _custom_form()))
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    labels = _labels(chat.messages[anchor])

    assert "Local machine — this host only" in labels, labels
    assert "Remote host" in labels, "an option with no description is just its label"


async def test_a_typed_answer_is_reviewed_then_sent_by_its_field_key() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _custom_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Type your own answer")), None)
    await boundary.text(chat.message_update("both hosts"), None)

    review = unescape(chat.messages[anchor].text)
    assert "Review your answers" in review
    assert "both hosts" in review
    assert sessions.form_answers == [], "typing an answer is not submitting it"

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)

    assert sessions.form_answers == [("frm_custom", {"q0": "both hosts"})]


async def test_an_oversized_typed_answer_is_refused_and_nothing_is_sent() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _custom_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Type your own answer")), None)

    await boundary.text(chat.message_update("x" * 1001), None)

    assert sessions.form_answers == []
    assert "up to 1000 characters" in unescape(chat.messages[anchor].text)


async def test_an_oversized_typed_answer_keeps_the_question_and_the_answers_so_far() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    first, second = _two_field_form().fields
    form = PendingForm("frm_2", "Questions", (first, replace(second, custom=True)))
    sessions = _Sessions(_record(), None, form)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    for label in ("Answer question", "Local machine", "Type your own answer"):
        await boundary.callback(chat.press(_token(chat.messages[anchor], label)), None)

    await boundary.text(chat.message_update("x" * 1001), None)

    page = unescape(chat.messages[anchor].text)
    assert "up to 1000 characters" in page
    assert "Question 2 of 2" in page
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Type your own answer")), None)
    await boundary.text(chat.message_update("shorter"), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)
    assert sessions.form_answers == [("frm_2", {"q0": "local", "q1": "shorter"})]


async def test_a_typed_answer_is_never_read_as_a_command_or_a_relay() -> None:
    """The sentence is a field value and nothing else: no shell line, no prompt, no keys."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _custom_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Type your own answer")), None)

    await boundary.text(chat.message_update("! rm -rf /tmp/x"), None)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)

    assert sessions.form_answers == [("frm_custom", {"q0": "! rm -rf /tmp/x"})]


async def test_a_fifth_option_opens_the_paged_flow_rather_than_hiding_it() -> None:
    """The inline row holds four; a fifth must not become invisible."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    form = PendingForm(
        form_id="frm_five",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                description="Which one?",
                options=tuple(FormOption(f"o{i}", f"Option {i}") for i in range(1, 6)),
            ),
        ),
    )
    sessions = _Sessions(_record(), None, form)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Answer question" in labels
    assert "Option 5" not in labels

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    page = _labels(chat.messages[anchor])
    assert "Option 5" in page
    assert "Review" in page


async def test_a_form_with_more_options_than_a_page_pages_to_the_last_one() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    form = PendingForm(
        form_id="frm_nine",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                description="Which one?",
                options=tuple(FormOption(f"o{i}", f"Option {i}") for i in range(1, 10)),
            ),
        ),
    )
    sessions = _Sessions(_record(), None, form)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)

    assert "Option 8" in _labels(chat.messages[anchor])
    assert "Option 9" not in _labels(chat.messages[anchor])
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Next")), None)
    assert "Option 9" in _labels(chat.messages[anchor])

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Option 9")), None)
    assert "Review your answers" in unescape(chat.messages[anchor].text)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Submit answers")), None)

    assert sessions.form_answers == [("frm_nine", {"q0": "o9"})]


async def test_a_field_type_this_project_has_not_measured_is_answered_in_the_pane() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    form = PendingForm(
        form_id="frm_number",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="number",
                description="How many?",
                options=(FormOption("1", "One"),),
            ),
        ),
    )
    boundary = _boundary(_Sessions(_record(), None, form))

    anchor = await _detail(chat, boundary)
    assert "Answer question" not in _labels(chat.messages[anchor])
    assert "only be answered in its pane" in unescape(chat.messages[anchor].text)
    # A button drawn by an earlier version still says why.
    page = await boundary.sessions._form_open(str(_SESSION))
    assert "answer it in the pane" in unescape(page.text)


async def test_a_question_whose_wording_changed_is_not_answered_by_old_buttons() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _two_field_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    token = _token(chat.messages[anchor], "Local machine")

    sessions.form = replace(
        _two_field_form(),
        fields=(
            replace(_two_field_form().fields[0], title="A different question"),
            _two_field_form().fields[1],
        ),
    )
    await boundary.callback(chat.press(token), None)

    assert sessions.form_answers == [], "the wording the owner read is part of the binding"
    assert "changed" in unescape(chat.messages[anchor].text)


async def test_same_text_different_permission_id_never_receives_old_decision():
    for decision in ("Allow once", "Always allow", "Deny"):
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        sessions = _Sessions(_record(), _pending())
        boundary = _boundary(sessions)
        anchor = await _detail(chat, boundary)
        token = _token(chat.messages[anchor], decision)
        sessions.pending = replace(_pending(), request_id="per_other")
        await boundary.callback(chat.press(token), None)
        assert sessions.answers == []


async def test_persistent_grant_requires_a_visible_pattern():
    for save in ((), ("s" * 1501,), ("ok", "hidden\x00")):
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        sessions = _Sessions(_record(), replace(_pending(), save=save))
        boundary = _boundary(sessions)
        anchor = await _detail(chat, boundary)
        assert "Always allow" not in _labels(chat.messages[anchor])


async def test_paged_dismiss_does_not_send_a_stale_delete():
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), None, _two_field_form())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Answer question")), None)
    sessions.form = replace(sessions.form, form_id="frm_new")
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Dismiss")), None)
    assert sessions.cancelled == []
