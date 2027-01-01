"""What an answer to a form is an answer to, and which fields a surface may offer.

Both frontends answer a form through the same use case, so the rule about *when* an answer is
still an answer to what was shown belongs here rather than in either surface (DEC-043: the
shared rule is asked once, the sentence around a refusal stays with the file). The measured
provider shape is one form with several declared fields, each with options, a `custom` flag
that means "the owner may type something else", and a `multiple` flag.

Two questions are asked from here and they are deliberately different:

* **Can an answer be sent at all?** A field that takes several values has no single keyed
  value to send, so a surface that cannot offer the measured multi-select refuses the field
  and points at the pane instead of guessing which of several values was meant.
* **Can it be settled with one press?** A form whose only field is one choice with no typed
  route is answered inline; anything else opens the paged flow, because a field the owner
  never saw must not be settled by the first one.

Every transition re-reads the form and compares `form_exact` with what was shown. A press or a
typed answer that finds a different tuple settles nothing.
"""

from __future__ import annotations

from collections.abc import Mapping

from remote_agents.ports.agent_control import FormField, PendingForm

#: The field types this project has measured and can answer.
#:
#: The published 2.5.1 schema declares string, number, integer, boolean, multiselect and
#: external fields. Only `string` has been observed in a real form and answered end to end, so
#: only `string` is offered: an unknown type with options is not "probably a choice", it is a
#: reply shape nobody has seen, and a surface that sent a string for it would be guessing.
SUPPORTED_TYPES: frozenset[str] = frozenset({"string"})

#: The longest typed answer a surface will send for a custom field.
#:
#: A form answer is one value the provider put in front of the owner, not a prompt. Bounded so
#: a paste cannot become an essay the surface never showed, and so the same bound applies on
#: both frontends rather than twice, differently.
MAX_ANSWER_CHARS = 1000


QUESTION_CHANGED = (
    "The question changed since this was shown. Nothing was sent. Refresh the session."
)
"""What both surfaces say to an answer for a form that is no longer the one shown."""

QUESTION_GONE = (
    "Nothing was sent: that question is no longer waiting. It was answered in the pane, or its "
    "agent cannot be reached."
)
"""The same, when no form is there any more."""


FORM_IN_ITS_PANE = "That question can only be answered in its pane."
"""What the bot says of a form that `answerable_form` refuses."""


def form_exact(form: PendingForm) -> tuple:
    """Everything about a form that an answer is an answer to.

    Keys, types, option values, labels and descriptions, multi-select and custom, in order. The
    description is included because the owner chose while reading it: a choice whose label
    survived but whose explanation changed is not the choice that was agreed. A press that
    finds a different tuple at the server settles nothing.
    """
    return (
        form.form_id,
        form.generation,
        form.payload_digest,
        # The question as it was displayed: a form whose title or field wording changed is not
        # the form the owner read, even when every key and option survived.
        form.title,
        tuple(
            (
                field.key,
                field.type,
                field.title,
                field.description,
                tuple((option.value, option.label, option.description) for option in field.options),
                field.multiple,
                field.custom,
            )
            for field in form.fields
        ),
    )


def not_the_one_shown(form: PendingForm | None) -> str:
    """What to say when `form`, read again, is not the one an answer was for."""
    return QUESTION_GONE if form is None else QUESTION_CHANGED


def answerable(field: FormField) -> bool:
    """Whether a surface may offer this field as a keyed answer at all.

    A multi-select field is refused: the measured screen lets the owner choose several values
    and this project has not observed the reply shape for them, so a surface that sent one
    value would be deciding which of several the owner meant. A field whose type is outside
    `SUPPORTED_TYPES` is refused for the same class of reason -- a `number` field is not a
    string because it happens to carry options. Options or a `custom` flag are what make a
    field answerable; a field with neither has nothing this project knows how to fill.
    """
    return (
        field.type in SUPPORTED_TYPES and not field.multiple and bool(field.options or field.custom)
    )


def answerable_form(form: PendingForm) -> bool:
    """Whether every field of this form can be answered from a surface without the pane."""
    return all(answerable(field) for field in form.fields)


def takes_answer(form: PendingForm, answer: Mapping[str, str]) -> bool:
    """Whether `answer` gives every field of the form, and no other, a value the field takes."""
    if not answerable_form(form) or set(answer) != {field.key for field in form.fields}:
        return False
    for field in form.fields:
        value = answer[field.key]
        if not isinstance(value, str) or (
            value not in {option.value for option in field.options}
            and not (field.custom and value.strip() and len(value) <= MAX_ANSWER_CHARS)
        ):
            return False
    return True


def settles_inline(field: FormField) -> bool:
    """Whether one press can settle this field, with no typing and no second field.

    A `custom` field is excluded even when it carries options: the provider offered the owner
    the chance to type their own answer, and a surface that drew only the buttons would decide
    that chance away. An option that carries a description is excluded for the same reason one
    step down -- the row that settles it would show a label the provider explained, so the
    owner would be choosing without the sentence that belongs to the choice.
    """
    return (
        answerable(field)
        and bool(field.options)
        and not field.custom
        and not any(option.description for option in field.options)
    )
