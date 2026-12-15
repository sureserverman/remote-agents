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

from remote_agents.ports.agent_control import FormField, PendingForm

#: The longest typed answer a surface will send for a custom field.
#:
#: A form answer is one value the provider put in front of the owner, not a prompt. Bounded so
#: a paste cannot become an essay the surface never showed, and so the same bound applies on
#: both frontends rather than twice, differently.
MAX_ANSWER_CHARS = 1000


def form_exact(form: PendingForm) -> tuple:
    """Everything about a form that an answer is an answer to.

    Keys, types, option values, labels and descriptions, multi-select and custom, in order. The
    description is included because the owner chose while reading it: a choice whose label
    survived but whose explanation changed is not the choice that was agreed. A press that
    finds a different tuple at the server settles nothing.
    """
    return (
        form.form_id,
        tuple(
            (
                field.key,
                field.type,
                tuple((option.value, option.label, option.description) for option in field.options),
                field.multiple,
                field.custom,
            )
            for field in form.fields
        ),
    )


def answerable(field: FormField) -> bool:
    """Whether a surface may offer this field as a keyed answer at all.

    A multi-select field is refused: the measured screen lets the owner choose several values
    and this project has not observed the reply shape for them, so a surface that sent one
    value would be deciding which of several the owner meant. Options or a `custom` flag are
    what make a field answerable; a field with neither has nothing this project knows how to
    fill.
    """
    return not field.multiple and bool(field.options or field.custom)


def answerable_form(form: PendingForm) -> bool:
    """Whether every field of this form can be answered from a surface without the pane."""
    return all(answerable(field) for field in form.fields)


def settles_inline(field: FormField) -> bool:
    """Whether one press can settle this field, with no typing and no second field.

    A `custom` field is excluded even when it carries options: the provider offered the owner
    the chance to type their own answer, and a surface that drew only the buttons would decide
    that chance away. An option that carries a description is excluded for the same reason one
    step down -- the row that settles it would show a label the provider explained, so the
    owner would be choosing without the sentence that belongs to the choice.
    """
    return (
        bool(field.options)
        and not field.multiple
        and not field.custom
        and not any(option.description for option in field.options)
    )
