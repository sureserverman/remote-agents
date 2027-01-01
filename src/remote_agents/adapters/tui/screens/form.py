"""The console's answer to a form an agent is blocked on, one field per screen.

A form is one answer to one question, and the measured provider shape declares several fields.
A surface that showed the first one and called the result answered has decided something the
owner never saw, so this screen walks the fields in order, carries every answer, and shows the
whole set again before anything is sent (DEC-008, DEC-043).

**The console answers forms here and permissions in the pane, and the split is deliberate.**
Typing into the pane is the console's native interaction for a permission prompt — the agent's
own keys, its own confirmation, its own text -- and this screen does not replace it (DEC-047).
A form is different: the provider publishes it as structured fields with values, so the shared
use case can answer it exactly, and both frontends then send the same keyed answer.

**Nothing here invents a value.** A field the owner may type into gets a typed-entry step bound
to *that* field's key; a field that takes several values is refused here, because this project
has not measured the multi-value reply and a surface that sent one value would be choosing
which of several the owner meant.
"""

from __future__ import annotations

from textual.content import Content
from textual.widgets import Input, OptionList

from remote_agents.adapters.tui.model import _BACK
from remote_agents.adapters.tui.screens.base import NEVER_EMPTY, ChoiceScreen
from remote_agents.application.session_form import (
    MAX_ANSWER_CHARS,
    QUESTION_GONE,
    answerable_form,
    form_exact,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import FormField, PendingForm

#: `QUESTION_CHANGED` tells its reader to refresh the session. From here that is the way back,
#: which reads the session again; this screen has nothing of its own to refresh.
_CHANGED = (
    "The question changed since this was shown. Nothing was sent. Go back to the session to see it."
)


class SessionFormScreen(ChoiceScreen):
    """One field at a time, then a review, then one submission."""

    #: Every field is fixed by the form this screen opened on, so an empty list is not a
    #: state: it is the form having gone, and that is answered with a Back row and a sentence.
    empty_state = NEVER_EMPTY

    position = "SESSION_FORM"
    crumb = "Question"

    #: A typed answer is work escape would discard, so the flag that greys the flow jumps
    #: while the owner types is set -- the same treatment every committing entry gets. It pairs
    #: with `submit`, which is what this screen's entry commits, as on every committing screen.
    entry_is_a_commitment = True

    #: The box is drawn from mount, empty, and is where a typed answer goes. Shown rather than
    #: hidden-until-asked for the reason the flag above exists: a screen whose entry appears only
    #: after a press is one where the owner can still be mid-sentence when a global key fires,
    #: and the placeholder is what says the box is for an answer.
    filter_placeholder = "Type an answer"

    def __init__(self, session_value: str, form: PendingForm) -> None:
        """Open on the form that was read for the detail's Answer question row.

        The form is passed rather than read again for the reason the detail passes its record:
        the decision to open this screen was taken against one read, and re-reading here would
        be a second, later opinion the caller never saw. Every later transition re-reads and
        compares `form_exact`, which is where the guarantee actually lives.
        """
        super().__init__()
        self.session_value = session_value
        self._form = form
        self._exact = form_exact(form)
        self._answers: dict[str, str] = {}
        self._index = 0
        #: The field the words in the entry are an answer for, or None where they answer none.
        #: Set together with the entry's value and never apart from it, so a late read of the
        #: box cannot give one field's words to another.
        self._typing: int | None = None

    about_one_session = True

    def subject_session(self) -> str | None:
        """This screen is about one session and holds its id, so an F-key acts on that one."""
        return self.session_value

    async def populate(self) -> None:
        await self._render_field()

    # -- reading ---------------------------------------------------------------------------

    async def _current(self) -> PendingForm | None:
        """The form that is pending now, if it is still the one this screen opened on.

        A form that changed, or that is gone, is not answered from here: the rows the owner is
        looking at no longer describe it, and sending the gathered answers would settle
        whatever replaced it. The screen draws a Back row and says so rather than leaving.
        """
        try:
            session_id = SessionId.parse(self.session_value)
        except ValueError:
            self._settle("That session is no longer available.")
            return None
        try:
            form = await self.services.backend.sessions.pending_form(session_id)
        except Exception:
            self._settle("The question could not be read. Nothing was sent.")
            return None
        if form is None or form_exact(form) != self._exact:
            self._settle(QUESTION_GONE if form is None else _CHANGED)
            return None
        return form

    def _settle(self, message: str) -> None:
        """Draw the only row left — Back — and say why nothing can be answered here."""
        self.hide_entry()
        self._typing = None
        self.set_status(message, severity="warning")
        self.show_choices((), trailing=((_BACK, "Back"),))

    # -- rendering -------------------------------------------------------------------------

    async def _render_field(self, *, unanswered: bool = False) -> None:
        """Draw one field; *unanswered* says it is shown because the review still lacks it."""
        form = await self._current()
        if form is None:
            return
        self._typing = None
        if not answerable_form(form):
            # A field that takes several values has no single keyed answer, and a field with
            # neither options nor a typed route has nothing this project knows how to fill.
            # The detail refuses to open this screen for one; this is the same rule asked
            # again, because the form can change shape between the read and the mount.
            self._settle("That question can only be answered in its pane.")
            return
        self._index = max(0, min(self._index, len(form.fields) - 1))
        field = form.fields[self._index]
        line = self._question_line(form, self._index)
        if unanswered:
            self.set_status(f"No answer yet: {line}", severity="warning")
        else:
            self.set_status(line)
        self._reset_entry(
            f"Your answer for {field.title or field.key}"
            if field.custom
            else "This field takes no typed answer",
            self._typed_answer(field),
        )
        if field.custom:
            self._typing = self._index
        self.show_choices(self._field_rows(), trailing=(self._back_row(),), highlight=0)

    def _field_rows(self) -> tuple[tuple[str, str | Content], ...]:
        """The rows of the field on screen, marked with the answer it has so far."""
        fields = self._form.fields
        field = fields[self._index]
        chosen = self._answers.get(field.key)
        entries: list[tuple[str, str | Content]] = []
        if field.description:
            # A row and not the hint: the list scrolls, so a question of any length is there whole
            # above its answers. The cursor rests on it, where Enter does nothing (DEC-007).
            entries.append(("question", Content(field.description)))
        for position, option in enumerate(field.options):
            mark = "✓ " if chosen == option.value else ""
            words = option.label
            if option.description:
                # Beside the label, as the permissions picker draws its choices: the provider's
                # explanation belongs to the option the owner is choosing between.
                words = f"{words} · {option.description}"
            entries.append((f"pick.{position}", f"{mark}{words}"))
        if field.custom:
            typed = self._typed_answer(field)
            entries.append(
                ("type", f"✓ Your own answer: {typed}" if typed else "Type your own answer")
            )
        if self._index > 0:
            entries.append(("previous", "‹ Previous field"))
        if self._index + 1 < len(fields):
            entries.append(("next", "Next field ›"))
        else:
            entries.append(("review", "Review answers"))
        entries.append(("dismiss", "Dismiss question"))
        return tuple(entries)

    def _back_row(self) -> tuple[str, str]:
        """Leaving drops what was gathered, so the row says so; it asks nothing (DEC-169)."""
        drops = " · the answers chosen so far will be dropped" if self._answers else ""
        return (_BACK, f"Back to session{drops}")

    def _typed_answer(self, field: FormField) -> str:
        """The answer kept for *field* when the owner wrote it, or "" when it is an option's."""
        answer = self._answers.get(field.key, "")
        return "" if any(option.value == answer for option in field.options) else answer

    async def _render_review(self) -> None:
        form = await self._current()
        if form is None:
            return
        self.hide_entry()
        self._typing = None
        if not answerable_form(form):
            self._settle("That question can only be answered in its pane.")
            return
        missing = [field for field in form.fields if field.key not in self._answers]
        if missing:
            self._index = form.fields.index(missing[0])
            await self._render_field(unanswered=True)
            return
        self.set_status("Review your answers, then submit them together.")
        entries = [
            (f"answer.{index}", self._answer_line(field)) for index, field in enumerate(form.fields)
        ]
        entries.append(("submit", "Submit answers"))
        entries.append(("reviewback", "‹ Back"))
        entries.append(("dismiss", "Dismiss question"))
        self.show_choices(
            tuple(entries),
            trailing=(self._back_row(),),
            highlight=0,  # on the answers, not on what sends them
        )

    def _reset_entry(self, placeholder: str, value: str) -> None:
        """Keep the box drawn and holding only this field's words, so no other field gets them.

        Written on every field change for exactly that reason: the entry stays on screen while
        the owner moves between fields, and text left in it would otherwise be submitted against
        whichever field happened to be current when they pressed enter.
        """
        if not self.showing:
            return
        entry = self.query_one("#filter", Input)
        entry.display = True
        entry.placeholder = placeholder
        entry.value = value
        # Kept words are added to: selected, as a focused box has them, the next key replaces all.
        entry.select_on_focus = False
        entry.cursor_position = len(value)

    @staticmethod
    def _question_line(form: PendingForm, index: int) -> str:
        field = form.fields[index]
        title = field.title or field.key
        return f"Question {index + 1} of {len(form.fields)} · {title}"

    def _answer_line(self, field: FormField) -> str:
        """What the owner chose, in the words they read; the value is what will be sent."""
        value = self._answers[field.key]
        label = next((option.label for option in field.options if option.value == value), value)
        return f"{field.title or field.key}: {label}"

    # -- transitions -----------------------------------------------------------------------

    async def choose(self, key: str) -> None:
        if key == _BACK:
            await self.tui.go_back()
            return
        # Here as well as on the box losing focus: a mouse press leaves the box and chooses a
        # row at once, and either may be told first.
        if not self._keep_typed() and key in {"previous", "next", "review"}:
            self._say_too_long()
            return
        if key.startswith("pick."):
            await self._pick(int(key.rsplit(".", 1)[-1]))
            return
        if key.startswith("answer."):
            # Review rows go back to the field they name: changing an answer is a return, not
            # a second form, and nothing is sent until Submit.
            self._index = int(key.rsplit(".", 1)[-1])
            await self._render_field()
            return
        if key == "type":
            await self._begin_typing()
            return
        if key == "previous":
            self._index = max(0, self._index - 1)
            await self._render_field()
            return
        if key == "next":
            self._index += 1
            await self._render_field()
            return
        if key == "review":
            await self._render_review()
            return
        if key == "reviewback":
            self._index = max(0, self._index)
            await self._render_field()
            return
        if key == "submit":
            await self._submit_review()
            return
        if key == "dismiss":
            await self._dismiss()

    async def _pick(self, position: int) -> None:
        form = await self._current()
        if form is None:
            return
        field = form.fields[self._index]
        if position >= len(field.options):
            await self._render_field()
            return
        self._answers[field.key] = field.options[position].value
        if self._index + 1 < len(form.fields):
            self._index += 1
            await self._render_field()
        else:
            await self._render_review()

    def _keep_typed(self) -> bool:
        """Take the words in the box as their field's answer; False if they are too long to be one.

        An empty box withdraws words kept before, and leaves a chosen option alone. The rows are
        reworded in place rather than filled again, so the cursor stays where it is.
        """
        if self._typing is None or not self.showing:
            return True
        field = self._form.fields[self._typing]
        answer = self.query_one("#filter", Input).value.strip()
        if len(answer) > MAX_ANSWER_CHARS:
            return False
        if answer == self._typed_answer(field):
            return True
        if answer:
            self._answers[field.key] = answer
        else:
            del self._answers[field.key]
        choices = self.query_one("#choices", OptionList)
        for key, prompt in (*self._field_rows(), self._back_row()):
            choices.replace_option_prompt(key, prompt)
        return True

    def _say_too_long(self) -> None:
        self.announce(
            f"Use an answer of up to {MAX_ANSWER_CHARS} characters. Nothing was sent.",
            severity="warning",
        )

    def on_input_blurred(self, event: Input.Blurred) -> None:
        """Leaving the box keeps what was typed in it, as Enter does, and moves nowhere."""
        event.stop()
        self._keep_typed()

    async def _begin_typing(self) -> None:
        """Hand the keyboard to the entry for *this* field, and nothing else can come out of it.

        The rows stay drawn: the field is in the status line, its question in the first row, and
        the placeholder names the field the answer is for. The box already holds the words kept
        for this field, if any, so they are edited rather than typed again.
        """
        form = await self._current()
        if form is None:
            return
        field = form.fields[self._index]
        if not field.custom:
            await self._render_field()
            return
        if self.showing:
            self.query_one("#filter", Input).focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self.submit(event.value)

    async def submit(self, _value: str) -> None:
        """Keep the typed sentence as its field's answer, and go on to what comes next.

        The box is read, not the message: a second Enter of one read carries the words of the
        field the first one has already left.
        """
        if not self.showing:
            return
        if self._typing is None:
            self.announce("That field takes no typed answer. Nothing was sent.", severity="warning")
            return
        if not self._keep_typed():
            self._say_too_long()
            return
        if not self.query_one("#filter", Input).value.strip():
            self.announce("An empty answer was not sent.", severity="warning")
            await self._render_field()
            return
        if self._typing + 1 < len(self._form.fields):
            self._index = self._typing + 1
            await self._render_field()
        else:
            await self._render_review()

    async def _submit_review(self) -> None:
        """Send every answer at once, if the form is still the one that was reviewed."""
        form = await self._current()
        if form is None:
            return
        if any(field.key not in self._answers for field in form.fields):
            self._settle("Some fields were left unanswered. Nothing was sent.")
            return
        sent = {field.key: self._answers[field.key] for field in form.fields}
        try:
            session_id = SessionId.parse(self.session_value)
        except ValueError:
            self._settle("That session is no longer available.")
            return
        try:
            answered = await self.services.backend.sessions.answer_form(
                session_id, form.form_id, sent, expected=form
            )
        except Exception:
            self.announce(
                "The answer may not have reached the session. Check it before answering again.",
                severity="warning",
            )
            await self._render_review()
            return
        if answered:
            self.announce("Answered.", severity="information")
        else:
            self.announce(
                "The answer was not confirmed. Check the pane before acting again.",
                severity="warning",
            )
        await self.tui.go_back()

    async def _dismiss(self) -> None:
        """Settle the form without an answer. One call, and its outcome is what is said."""
        form = await self._current()
        if form is None:
            return
        try:
            session_id = SessionId.parse(self.session_value)
        except ValueError:
            self._settle("That session is no longer available.")
            return
        try:
            cancelled = await self.services.backend.sessions.cancel_form(
                session_id, form.form_id, expected=form
            )
        except Exception:
            self.announce(
                "The question may not have been dismissed. Check the session.",
                severity="warning",
            )
            return
        self.announce(
            "Dismissed the question."
            if cancelled
            else "Dismissal was not confirmed. Check the pane.",
            severity="information" if cancelled else "warning",
        )
        await self.tui.go_back()


__all__ = ["SessionFormScreen"]
