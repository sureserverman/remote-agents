"""The console's form answer: every field, a review, and one submission.

The bot answers the same form as a paged flow (DEC-043), and the console's rows are the same
decision through the same use case: one field per screen with its options and their
descriptions, a typed route where the provider offers one, a review of every answer, and one
`answer_form` call whose keys are the provider's field keys. Nothing is sent before Submit, and
a form that changed under the screen settles nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from textual.widgets import Input, OptionList
from tui_feedback import announcements
from tui_positions import position

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("opencode"),
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Sessions(SessionUseCaseDouble):
    record: SessionRecord = field(default_factory=_record)
    form: PendingForm | None = None
    answers: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        return (self.record,)

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return (self.record,)

    async def copy_attach(self, _session_id) -> str | None:
        return None

    async def pending_form(self, _session_id):
        return self.form

    async def answer_form(self, _session_id, form_id, answer, *, expected):
        self.answers.append((form_id, dict(answer)))
        if self.form is None:
            return False
        self.form = None
        return True

    async def cancel_form(self, _session_id, form_id, *, expected):
        self.cancelled.append(form_id)
        if self.form is None:
            return False
        self.form = None
        return True


def _app(sessions: _Sessions) -> RemoteAgentsTui:
    backend = backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        refresh_catalogue=lambda: (_EXISTING,),
        catalogue=(_EXISTING,),
    )
    return RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


def _keys(app: RemoteAgentsTui) -> list[str]:
    return [option.id for option in app.screen.query_one("#choices", OptionList).options]


def _two_fields() -> PendingForm:
    """Two fields, a fifth option, descriptions, different labels and wire values."""
    return PendingForm(
        form_id="frm_tui",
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
            ),
            FormField(
                key="q1",
                type="string",
                title="Mode",
                description="How carefully should it run?",
                options=(
                    FormOption("a", "One"),
                    FormOption("b", "Two"),
                    FormOption("c", "Three"),
                    FormOption("d", "Four"),
                    FormOption("e", "Five"),
                ),
            ),
        ),
    )


async def _open(app: RemoteAgentsTui, pilot) -> None:
    await app.show_detail(str(app.services.backend.sessions.record.session_id))
    await pilot.pause()
    await app.screen.choose("form")
    await pilot.pause()


async def test_a_pending_form_lists_one_answer_row_and_nothing_is_sent() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        rows = _rows(app)
    assert "Answer question" in rows
    assert sessions.answers == []


async def test_a_form_this_project_cannot_fill_is_a_pane_fact_not_a_button() -> None:
    """A multi-select field has no single keyed answer, so the row says where to answer it."""
    form = PendingForm(
        form_id="frm_multi",
        title="Questions",
        fields=(
            FormField(
                key="q0",
                type="string",
                options=(FormOption("a", "One"),),
                multiple=True,
            ),
        ),
    )
    sessions = _Sessions(form=form)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        rows = _rows(app)
        keys = _keys(app)
    assert "Answer question" not in rows
    assert any("answer it in its pane" in row for row in rows)
    assert "form" not in keys, "a fact row, not something to press"


async def test_a_long_question_is_drawn_whole() -> None:
    from tui_feedback import drawn

    asked = "Which of the two folders should the finished report be written to, " * 3 + "please?"
    form = _two_fields()
    first = replace(form.fields[0], title="Where the report goes " * 6, description=asked)
    sessions = _Sessions(form=replace(form, fields=(first, *form.fields[1:])))
    app = _app(sessions)
    async with app.run_test(size=(60, 40)) as pilot:
        await _open(app, pilot)
        shown = drawn(app, "#choices").translate(dict.fromkeys(map(ord, "▊▎")))
        assert " ".join(asked.split()) in " ".join(shown.split())
        assert " ".join(first.title.split()) in drawn(app)


async def test_enter_pressed_again_and_again_answers_nothing() -> None:
    """The cursor rests on the question and then on the answers, never on what sends them."""
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        for _ in range(8):
            await pilot.press("enter")
            await pilot.pause()
        await app.screen.choose("pick.0")
        await pilot.pause()
        await app.screen.choose("pick.0")
        await pilot.pause()
        assert "submit" in _keys(app)
        for _ in range(8):
            await pilot.press("enter")
            await pilot.pause()
    assert sessions.answers == [] and sessions.cancelled == []


async def test_the_longest_question_can_be_read_to_its_end_on_a_small_screen() -> None:
    form = _two_fields()
    asked = "Explain it all. " * 49 + "And the last words."
    first = replace(form.fields[0], description=asked)
    app = _app(_Sessions(form=replace(form, fields=(first, *form.fields[1:]))))
    async with app.run_test(size=(50, 20)) as pilot:
        await _open(app, pilot)
        rows = app.screen.query_one("#choices", OptionList)
        assert rows.options[0].id == "question" and str(rows.options[0].prompt) == asked
        assert rows.highlighted == 0 and rows.scroll_offset.y == 0
        # Every line of it can be scrolled to: the list holds more than it shows.
        assert rows.virtual_size.height > rows.size.height


@pytest.mark.parametrize("size", [(80, 24), (50, 20), (100, 16)])
async def test_a_question_of_any_length_leaves_room_for_the_answers(size) -> None:
    form = _two_fields()
    first = replace(form.fields[0], title="A long title " * 12, description="Explain it all. " * 80)
    app = _app(_Sessions(form=replace(form, fields=(first, *form.fields[1:]))))
    async with app.run_test(size=size) as pilot:
        await _open(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.size.height >= 2 and choices.region.bottom <= size[1]


async def test_the_first_field_shows_its_options_and_the_typed_route() -> None:
    sessions = _Sessions(
        form=replace(
            _two_fields(),
            fields=(
                FormField(
                    key="q0",
                    type="string",
                    title="Target",
                    description="Which target should the drill use?",
                    options=(FormOption("local", "Local machine", "this host only"),),
                    custom=True,
                ),
            ),
        )
    )
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        rows = _rows(app)
        step = position(app)
    assert "Local machine · this host only" in rows, rows
    assert "Type your own answer" in rows
    assert step == "SESSION_FORM"


async def test_each_field_is_answered_then_reviewed_then_submitted_together() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("pick.0")
        await pilot.pause()
        assert "Question 2 of 2" in str(app.screen.query_one("#status").content)
        assert sessions.answers == [], "nothing is sent before the review"

        await app.screen.choose("pick.4")
        await pilot.pause()
        rows = _rows(app)
        assert any("Target: Local machine" in row for row in rows), rows
        assert any("Mode: Five" in row for row in rows), rows

        await app.screen.choose("submit")
        await pilot.pause()
        step = position(app)

    assert sessions.answers == [("frm_tui", {"q0": "local", "q1": "e"})], (
        "the wire values are sent, not the labels the owner read"
    )
    assert step == "SESSION_DETAIL", "a submitted form returns to the detail"


async def test_back_from_the_review_returns_to_the_last_field_and_sends_nothing() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("pick.0")
        await pilot.pause()
        await app.screen.choose("pick.1")
        await pilot.pause()
        await app.screen.choose("reviewback")
        await pilot.pause()
        status = str(app.screen.query_one("#status").content)

    assert "Question 2 of 2" in status
    assert sessions.answers == []


async def test_a_typed_answer_is_bound_to_the_field_that_asked_for_it() -> None:
    form = replace(
        _two_fields(),
        fields=(
            FormField(
                key="q0",
                type="string",
                title="Target",
                options=(FormOption("local", "Local machine"),),
                custom=True,
            ),
            FormField(key="q1", type="string", title="Mode", custom=True),
        ),
    )
    sessions = _Sessions(form=form)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("type")
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        assert entry.display and entry.has_focus
        entry.value = "both hosts"
        await pilot.press("enter")
        await pilot.pause()
        assert sessions.answers == [], "typing is not submitting"

        await app.screen.choose("type")
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        entry.value = "careful"
        await pilot.press("enter")
        await pilot.pause()
        await app.screen.choose("submit")
        await pilot.pause()

    assert sessions.answers == [("frm_tui", {"q0": "both hosts", "q1": "careful"})]


async def test_an_oversized_typed_answer_is_refused_and_nothing_is_sent() -> None:
    form = PendingForm(
        form_id="frm_big",
        title="Questions",
        fields=(FormField(key="q0", type="string", title="Name", custom=True),),
    )
    sessions = _Sessions(form=form)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("type")
        await pilot.pause()
        app.screen.query_one("#filter", Input).value = "x" * 1001
        await pilot.press("enter")
        await pilot.pause()
        warned = announcements(app, severity="warning")

    assert any("up to 1000 characters" in said for said in warned), warned
    assert sessions.answers == []


async def test_dismissing_settles_the_form_once_without_an_answer() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("dismiss")
        await pilot.pause()
        step = position(app)

    assert sessions.cancelled == ["frm_tui"]
    assert sessions.answers == []
    assert step == "SESSION_DETAIL"


async def test_a_form_that_changed_under_the_screen_settles_nothing() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("pick.0")
        await pilot.pause()
        sessions.form = replace(_two_fields(), form_id="frm_other")
        await app.screen.choose("pick.1")
        await pilot.pause()
        status = str(app.screen.query_one("#status").content)
        rows = _rows(app)

    assert "The question changed" in status
    assert rows == ["Back"]
    assert sessions.answers == []


async def test_the_review_lists_every_answer_and_one_submit_row() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("pick.0")
        await pilot.pause()
        await app.screen.choose("pick.1")
        await pilot.pause()
        rows = _rows(app)
        keys = _keys(app)

    assert "Submit answers" in rows
    assert keys.count("submit") == 1
    assert sessions.answers == []


async def test_a_review_row_returns_to_the_field_it_names_without_sending() -> None:
    sessions = _Sessions(form=_two_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("pick.0")
        await pilot.pause()
        await app.screen.choose("pick.1")
        await pilot.pause()
        await app.screen.choose("answer.0")
        await pilot.pause()
        status = str(app.screen.query_one("#status").content)
        chosen = [
            str(option.prompt)
            for option in app.screen.query_one("#choices", OptionList).options
            if str(option.prompt).startswith("✓")
        ]

    assert "Question 1 of 2" in status
    assert chosen == ["✓ Local machine · this host only"], "the answer gathered is still shown"
    assert sessions.answers == []


def _typed_fields() -> PendingForm:
    """A field with an option and a typed route, then one that is only typed."""
    return replace(
        _two_fields(),
        fields=(
            FormField(
                key="q0",
                type="string",
                title="Target",
                options=(FormOption("local", "Local machine"),),
                custom=True,
            ),
            FormField(key="q1", type="string", title="Mode", custom=True),
        ),
    )


async def _enter_on(app: RemoteAgentsTui, pilot, key: str) -> None:
    """Put the cursor on the row *key* and press Enter, as the owner does."""
    choices = app.screen.query_one("#choices", OptionList)
    assert choices.has_focus
    choices.highlighted = choices.get_option_index(key)
    await pilot.press("enter")
    await pilot.pause()


async def _type_words(app: RemoteAgentsTui, pilot, words: str) -> None:
    await app.screen.choose("type")
    await pilot.pause()
    await pilot.press(*(("space" if letter == " " else letter) for letter in words))


async def test_words_left_with_tab_are_the_fields_answer() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type_words(app, pilot, "both hosts")
        await pilot.press("tab")
        await pilot.pause()
        assert "✓ Your own answer: both hosts" in _rows(app)
        await _enter_on(app, pilot, "next")
        await _type_words(app, pilot, "careful")
        await pilot.press("tab")
        await pilot.pause()
        await _enter_on(app, pilot, "review")
        assert "submit" in _keys(app), _rows(app)
        await app.screen.choose("submit")
        await pilot.pause()
    assert sessions.answers == [("frm_tui", {"q0": "both hosts", "q1": "careful"})]


async def test_words_kept_for_a_field_are_added_to_not_replaced() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type_words(app, pilot, "both hosts")
        await pilot.press("tab")
        await pilot.pause()
        await _type_words(app, pilot, " now")
        await pilot.press("tab")
        await pilot.pause()
        assert "✓ Your own answer: both hosts now" in _rows(app)


async def test_words_left_with_the_mouse_are_kept_for_their_own_field() -> None:
    """The press that leaves the box also leaves the field: the words belong to the one typed in."""
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type_words(app, pilot, "both hosts")
        at = _keys(app).index("next")
        await pilot.click("#choices", offset=(6, at + 1))
        await pilot.pause()
        assert "Question 2 of 2" in str(app.screen.query_one("#status").content)
        assert app.screen.query_one("#filter", Input).value == ""
        await app.screen.choose("previous")
        await pilot.pause()
        assert app.screen.query_one("#filter", Input).value == "both hosts"


async def test_an_option_chosen_after_typing_replaces_the_words() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type_words(app, pilot, "both hosts")
        await pilot.press("tab")
        await pilot.pause()
        await _enter_on(app, pilot, "pick.0")
        await app.screen.choose("previous")
        await pilot.pause()
        rows, box = _rows(app), app.screen.query_one("#filter", Input).value
    assert "✓ Local machine" in rows and "Type your own answer" in rows
    assert box == ""


async def test_words_deleted_again_are_no_answer() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type_words(app, pilot, "no")
        await pilot.press("tab")
        await pilot.pause()
        await app.screen.choose("type")
        await pilot.pause()
        await pilot.press("end", "backspace", "backspace", "tab")
        await pilot.pause()
        rows = _rows(app)
    assert "Type your own answer" in rows
    assert "Back to session" in rows


async def test_words_too_long_to_send_stay_in_the_box_and_hold_the_field() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("type")
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        entry.value = "x" * 1001
        await pilot.press("enter")
        await pilot.pause()
        assert len(entry.value) == 1001
        await pilot.press("tab")
        await pilot.pause()
        await _enter_on(app, pilot, "next")
        warned = announcements(app, severity="warning")
        status = str(app.screen.query_one("#status").content)
    assert len(entry.value) == 1001
    assert "Question 1 of 2" in status
    assert sum("up to 1000 characters" in said for said in warned) == 2, warned


async def test_review_with_a_field_open_names_the_question_without_an_answer() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose("next")
        await pilot.pause()
        await app.screen.choose("review")
        await pilot.pause()
        first = str(app.screen.query_one("#status").content)
        await app.screen.choose("pick.0")
        await pilot.pause()
        await app.screen.choose("review")
        await pilot.pause()
        second = str(app.screen.query_one("#status").content)
    assert first == "No answer yet: Question 1 of 2 · Target"
    # The field already on screen is the one missing, where the press looked dead.
    assert second == "No answer yet: Question 2 of 2 · Mode"


async def test_back_says_what_it_drops_and_asks_nothing() -> None:
    sessions = _Sessions(form=_typed_fields())
    app = _app(sessions)
    dropping = "Back to session · the answers chosen so far will be dropped"
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert "Back to session" in _rows(app)
        await app.screen.choose("pick.0")
        await pilot.pause()
        assert dropping in _rows(app)
        await _type_words(app, pilot, "slow")
        await pilot.press("enter")
        await pilot.pause()
        assert "submit" in _keys(app) and dropping in _rows(app)
        await _enter_on(app, pilot, _keys(app)[-1])
        step = position(app)
    assert step == "SESSION_DETAIL"
    assert sessions.answers == [] and sessions.cancelled == []


def _numbered(length: int) -> str:
    """A question of *length* characters in which every word is different."""
    return " ".join(f"word{index:03}" for index in range(length // 8 + 1))[:length].rstrip()


async def _read_row(app: RemoteAgentsTui, pilot, key: str) -> tuple[set[str], int]:
    """Press *key* until the cursor leaves the row it is on: the words drawn, and the presses."""
    from tui_feedback import drawn

    choices = app.screen.query_one("#choices", OptionList)
    row, words, presses = choices.highlighted, set(), 0
    while choices.highlighted == row:
        words |= {word for word in drawn(app, "#choices").split() if word.startswith("word")}
        await pilot.press(key)
        await pilot.pause()
        presses += 1
        assert presses < 20, "the cursor never leaves the row"
    return words, presses


@pytest.mark.parametrize("down, up", [("down", "up"), ("j", "k")])
async def test_a_question_taller_than_the_list_is_paged_with_the_keys(down, up) -> None:
    form = _two_fields()
    asked = _numbered(800)
    first = replace(form.fields[0], description=asked)
    app = _app(_Sessions(form=replace(form, fields=(first, *form.fields[1:]))))
    async with app.run_test(size=(50, 20)) as pilot:
        await _open(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.highlighted == 0
        read, presses = await _read_row(app, pilot, down)
        assert read == set(asked.split())
        assert presses > 1 and choices.highlighted == 1
        await pilot.press(up)
        await pilot.pause()
        read, _ = await _read_row(app, pilot, up)
        assert read == set(asked.split())


async def test_a_row_that_fits_is_left_with_one_press() -> None:
    app = _app(_Sessions(form=_two_fields()))
    async with app.run_test(size=(50, 20)) as pilot:
        await _open(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        for expected in range(1, choices.option_count):
            await pilot.press("down")
            assert choices.highlighted == expected
        await pilot.press("down")
        assert choices.highlighted == 0
