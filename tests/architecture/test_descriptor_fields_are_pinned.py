"""`ProviderDescriptor`'s field set is pinned, so a seventh field is a decision, not drift.

The same treatment `Backend` gets in `test_frontends_share_one_backend.py`: the capability
set is read off the dataclass rather than restated, and pinned by length as well as by
content. DEC-061's clause matters here too — every capability is `<something> | None`,
because absence is a declared `None` a caller can read, never a probe and never an invented
value.
"""

from __future__ import annotations

import dataclasses
import types
import typing

#: The pin moved 5 -> 6 on 2026-09-03 by the plan
#: `2026-09-03-codex-remote-control-toggle-plan.md`, which added `remote_control`: the
#: host-level Remote Control toggle Codex publishes and the other three do not. Recorded
#: here rather than assumed, because DEC-070's whole claim is that growing this set is a
#: reviewable act and not drift.
#:
#: It moved 6 -> 7 on 2026-09-08 by the plan
#: `2026-09-08-...-sub-02-agent-glyphs-light-plan.md`, and that one grew the *identity*
#: half rather than this one: `glyph` is the mark a surface draws for a provider it has no
#: room to name. The two halves are pinned separately below because they obey opposite
#: rules -- a capability must admit `None` (DEC-061), an identity field must not.
#: It moved 7 -> 8 on 2026-09-09 by the plan
#: `2026-09-08-...-sub-05-answerable-dialogs-light-plan.md`, and this one grew the capability
#: half: `trust_dialog` is how an agent draws the folder-trust question, which is exactly a
#: capability with a real `None` -- `opencode` raises no such dialog on any host measured, and
#: that absence is what stops a Trust button appearing over a pane with no question on it.
#: It is also the first field carrying a *typed* value rather than an adapter object, which is
#: legal here for the reason the port's own docstring gives: five strings pull nothing into the
#: ports layer.
#: It moved 8 -> 9 on 2026-09-13 by the plan
#: `2026-09-13-reliable-limits-and-fkey-console-sub-03-fkey-console-plan.md`, and that one grew
#: *neither* half: `reserved_keys` names the tmux keys a provider's own agent already binds, so
#: the F-key console's root bindings pass them through to that pane instead of stealing them.
#: It is pinned as a third category with its own rule, stated in
#: `test_the_reservation_field_declares_an_empty_answer_rather_than_an_absence` below, because
#: the two existing rules are opposites and a reservation obeys neither: it carries a default,
#: so it is not identity, and its default is a real answer rather than a declared absence, so
#: it is not a capability either.
#: It moved 9 -> 10 on 2026-09-23 by the plan
#: `2026-09-22-steady-panes-and-prompt-relay-sub-02-prompt-relay-plan.md` (Task 2.1, DEC-099),
#: which grew the capability half: `composer` is how an agent draws its composer, busy state and
#: dialogs, which the prompt relay reads before it may type into a pane. A real `None` again: a
#: provider that declares no composer is never typed into.
#: It moved 10 -> 11 on 2026-09-28 by the plan
#: `2026-09-28-limit-lifecycle-sub-01-limit-stops-plan.md` (Task 2.1), which grew the
#: capability half: `limit_screen` is how an agent words a usage-limit stop -- the markers the
#: limit-screen watch looks for and the hint that names the window. A real `None`: an agent
#: with nothing measured is never watched for a limit.
#: It moved 11 -> 12 on 2026-10-08 by the plan `2026-10-08-small-backlog-closures-light-plan.md`
#: (Task 1.3, BL-101), which grew the identity half: `name` is what a surface with room for a
#: word calls the provider. It was a literal dict inside the Telegram adapter, so every other
#: surface wanting a name had to reach into that module or spell its own; `glyph`'s argument
#: (DEC-070) applies to it unchanged.
#: It moved 12 -> 13 on 2026-10-16 by the plan
#: `2026-10-15-codex-rollover-and-restart-resume-sub-04-codex-rollover-plan.md` (Task 1.1,
#: DEC-122), which grew the capability half: `adopt_template` is what a rollover types into a
#: successor of that provider. A real `None`: a provider with no ported handoff writer has
#: nothing to adopt with, and its sessions never roll over.
#: It moved 13 -> 14 on 2026-11-12 by the plan
#: `2026-11-12-codex-permissions-on-the-daemon-plan.md` (Task 1.2), which grew the capability
#: half: `thread_permissions` applies a preset to a running thread on the provider's shared
#: server. A real `None`: only Codex takes presets, and only after launch.
#: It moved 15 -> 16 on 2026-11-18 by the plan
#: `2026-11-18-backlog-sweep-sub-01-codex-sandbox-plan.md` (Stage 1 gate, BL-147, DEC-140),
#: which grew the capability half: `daemon` is the provider's turn-running process outside the
#: pane, whose AppArmor label `doctor` reads. A real `None`: only Codex runs turns in a daemon.
#: It moved 17 -> 18 on 2026-11-20 by the plan
#: `2026-11-18-backlog-sweep-sub-05-context-and-planless-rollover-plan.md` (Task 2.1, BL-119),
#: which grew neither half: `note_rollover` says whether a provider's sessions may roll over with
#: a note. A fourth category, the flag, pinned in `test_note_rollover_is_declared.py`: a plain
#: `bool` defaulting to `False`, because "not offered" is a declared answer, not an absence.
#: It did not move on 2026-11-20 for the same plan's Task 3.1 (BL-146): `owner_dialogs`, the
#: dialogs only the owner may answer, is a field of `ComposerScreen`, beside the `dialogs` each
#: of them must also be; it is pinned in `test_dialog_wordings_live_in_their_verticals.py`.
#: It moved 18 -> 19 on 2026-12-06 by the plan `2026-12-06-screen-change-hardening-plan.md`
#: (Task 2.1), which grew the capability half: `screen_check` is how to start the agent with no
#: login, so the service can read a new version's screens before the owner meets them. A real
#: `None`: Cursor refuses a dummy key and asks for a login, so it is never checked (OD-1).
#: It moved 20 -> 21 on 2026-12-15 by the plan
#: `2026-12-15-opencode-parity-repair-plan.md` (Task 2.1), which grew the capability half:
#: `runtime` is the server, ask control and host pairing a provider declares for the
#: generation installed. One field rather than three, because the trio is one shape and a
#: provider that has none of it says so with one `None`.
#: It moved 19 -> 20 on 2026-12-08 by the plan `2026-12-07-grok-build-migration-plan.md`
#: (Task 4.2), which grew the capability half: `confirm_resume` asks whether the agent still
#: holds a conversation for a folder before a restart resume launches it. Only Grok needs it:
#: an unknown id opens its session picker, and it reopens an id in its own recorded folder.
#: It moved 23 -> 24 on 2026-12-20 by the plan `2026-12-18-backlog-sweep-sub-03-grok-plan.md`
#: (Task 1.1, BL-154), which grew the capability half: `programs` declares the programs a
#: profile's alias may run when it runs more than one, so shared code stops naming
#: `cursor-agent` and Grok. A real `None`: a profile whose alias runs one program.
#: It did not move on 2026-12-22 (`2026-12-21-project-first-and-parity-sub-03-leftovers-plan.md`
#: Task 1.2): `programs` became `program`, the one program a pane must be verified to run.
#: It moved 24 -> 25 on 2026-12-22 by the plan
#: `2026-12-21-project-first-and-parity-sub-05-grok-parity-plan.md` (Task 2.2), which grew the
#: capability half: `context_screen` reads a session's context off the pane of an agent that
#: draws the figures and writes them nowhere this project reads. A real `None`: an agent with
#: files of its own is never captured for them.
#: It moved 25 -> 27 on 2026-12-22 by the plan
#: `2026-12-21-project-first-and-parity-sub-06-agent-controls-plan.md` (Task 1.1), which grew the
#: capability half: `launch_permissions` is the argument each preset becomes at launch. A real
#: `None`: Codex takes its preset on its daemon, after launch (`thread_permissions`), and OpenCode
#: on its server, before its pane (`server_permissions`, Task 1.3, the 27th).
#: It moved 27 -> 28 on 2026-12-22 by the same plan (Task 2.1): `turn_interrupt` is how a running
#: turn is ended with its session kept. A real `None`: OpenCode's `runtime` control does it.
#: It moved 28 -> 29 on 2026-12-23 by the plan
#: `2026-12-21-project-first-and-parity-sub-07-bot-answers-plan.md` (Task 2.1), which grew the
#: capability half: `ask_answers` reads and answers an agent's permission asks from outside its
#: pane. A real `None`: OpenCode's `runtime` control does it.
#: It moved 29 -> 30 on 2026-12-23 by the plan `2026-12-23-pi-and-antigravity-sub-01-pi-plan.md`
#: (Stage 3 gate), which grew the flags: `marks_unreported` says whether a row tells the owner that
#: none of our hooks are in the agent's settings. Pi's does, and no other agent's yet.
#: It moved 31 -> 32 on 2026-12-26 by the plan
#: `2026-12-26-settings-and-limits-redesign-sub-02-limit-accounts-plan.md` (Task 3.2), which grew
#: the capability half: `key_store` reads one provider's key from the agent's own login store, for
#: the accounts the composition hands it to. A real `None`: an agent whose store holds no such key.
#: It moved 32 -> 33 on 2026-12-28 by the plan
#: `2026-12-26-backlog-sweep-sub-04-live-permissions-plan.md` (Task 1.1), which grew the
#: capability half: `live_permissions` declares a provider's live choices and their session-
#: addressed applier. A real `None`: an agent whose running sessions offer no change.
#: It moved 33 -> 34 on 2026-12-28 by the plan
#: `2026-12-26-backlog-sweep-sub-05-model-and-effort-plan.md` (Task 2.1), which grew the
#: capability half: `model_defaults` declares how an agent takes a default model and effort
#: and the effort levels it accepts. A real `None`: an agent its record says is not offered.
#: It moved 34 -> 35 on 2026-12-29 by the plan `2026-12-29-review-fixes-plan.md` (Task 2.3), which
#: grew the capability half: `loaded_threads` reads the threads on a provider's shared server, as a
#: sign that a pane opened another one. A real `None`: an agent whose panes share no server.
#: It moved 35 -> 36 on 2026-12-29 by the plan
#: `2026-12-29-message-routes-sub-01-route-and-opencode-plan.md` (Task 1.1), which grew the
#: capability half: `message_route` is the agent's own way in for a message, which the one chooser
#: takes in place of the paste. A real `None`: an agent whose messages are typed into its pane.
#: It moved 36 -> 38 on 2026-12-30 by the same plan set: `message_inbox` below (Sub-plan 3), and
#: `compact` (`2026-12-29-message-routes-sub-04-steer-and-compact-plan.md`, Task 3.2), which grew
#: the capability half: it asks an agent to compact its conversation from outside the pane. A real
#: `None`: an agent that is compacted only by its own `/compact`.
#: It moved 38 -> 39 on 2026-12-30 by the same plan set
#: (`2026-12-29-message-routes-sub-06-state-from-events-plan.md`, Task 2.2), which grew the
#: capability half: `thread_watch` hears a session's turns and waits from the agent's shared
#: server. A real `None`: an agent whose server does not tell a second client.
#: It moved 39 -> 40 on 2026-12-31 by the plan `2026-12-31-agent-state-sub-01-honest-finish-plan.md`
#: (Task 4.3, BL-219), which grew the capability half: `standing_card` tells the question on the
#: screen from the next one, for an agent that reports other asks while one waits. A real `None`:
#: only Grok reports such asks.
#: It moved 40 -> 41 on 2027-01-01 by the plan
#: `2026-12-31-agent-state-sub-03-spend-and-last-answer-plan.md` (Task 4.1), which grew the
#: capability half: `last_answer` reads a session's last finished answer from the agent's server. A
#: real `None`: an agent that cannot be asked, whose pane the bot shows instead.
#: It moved 41 -> 42 on 2027-01-01 by the plan
#: `2026-12-31-agent-state-sub-04-claude-measured-and-telemetry-plan.md` (Task 2.1), which grew the
#: capability half: `telemetry_launch` is what a launch gains so that the agent exports its own
#: events to the service. A real `None`: an agent that exports none here.
_IDENTITY_FIELDS = ("profile_id", "glyph", "name")
_CAPABILITY_FIELDS = (
    "permission_presets",
    "launch_permissions",
    "server_permissions",
    "turn_interrupt",
    "ask_answers",
    "sessions",
    "usage",
    "hooks",
    "activity",
    "remote_control",
    "trust_dialog",
    "composer",
    "limit_screen",
    "context_screen",
    "adopt_template",
    "thread_permissions",
    "loaded_threads",
    "live_permissions",
    "daemon",
    "action_required_title",
    "screen_check",
    "confirm_resume",
    "runtime",
    "limits_source",
    "key_store",
    "remote_control_default",
    "program",
    "model_defaults",
    "message_route",
    "compact",
    "last_answer",
    "thread_watch",
    "standing_card",
    "telemetry_launch",
)
_RESERVATION_FIELDS = ("reserved_keys",)
_FLAG_FIELDS = ("note_rollover", "marks_unreported")
#: `limits_layout` answers for an agent that says nothing (the fixed grid), and `None` is another
#: answer: an agent that publishes no account limits has no row to lay out (DEC-200).
#: `message_inbox` is a folder's name, and empty for an agent that takes no message from a file
#: (2026-12-30, message-routes Sub-plan 3 Task 2.1).
#: `step_source` is what names an agent's steps, in words, and empty for an agent that tells none
#: (2026-12-31, agent-state Sub-plan 2 Task 2.1).
_DEFAULTED_FIELDS = ("limits_layout", "message_inbox", "step_source")


def _descriptor_fields() -> tuple[str, ...]:
    """`ProviderDescriptor`'s declared fields, read off the dataclass rather than restated."""
    from remote_agents.ports.provider_descriptor import ProviderDescriptor

    return tuple(ProviderDescriptor.__dataclass_fields__)


def test_the_descriptor_field_set_is_read_from_the_dataclass() -> None:
    """Every identity, capability, reservation, flag and defaulted field is pinned below.

    A new field is a decision.
    """
    fields = _descriptor_fields()
    expected = (
        len(_IDENTITY_FIELDS)
        + len(_CAPABILITY_FIELDS)
        + len(_RESERVATION_FIELDS)
        + len(_FLAG_FIELDS)
        + len(_DEFAULTED_FIELDS)
    )
    assert len(fields) == expected, (
        f"`ProviderDescriptor` now declares {len(fields)} fields, not {expected}. That may "
        "be fine — but every field is something a frontend reads as declared rather than "
        "discovers, so confirm the new field belongs here, decide whether it is identity, a "
        "capability, or a reservation, and update this pin deliberately."
    )
    assert fields[: len(_IDENTITY_FIELDS)] == _IDENTITY_FIELDS, (
        "the identity fields must come first and keep their order: all are required, and a "
        "required field declared after a defaulted one is a dataclass the interpreter refuses"
    )
    assert set(fields[len(_IDENTITY_FIELDS) :]) == set(
        _CAPABILITY_FIELDS + _RESERVATION_FIELDS + _FLAG_FIELDS + _DEFAULTED_FIELDS
    )


def test_no_identity_field_is_optional() -> None:
    """The mirror of the capability rule: identity has no honest absence to declare.

    A `glyph` defaulting to `None` would let a fifth vertical join the registry
    indistinguishable from a sibling and pass every contract in the kit — which is exactly
    the defect DEC-070 put the field here to remove.
    """
    from remote_agents.ports import provider_descriptor

    hints = typing.get_type_hints(provider_descriptor.ProviderDescriptor)
    fields = provider_descriptor.ProviderDescriptor.__dataclass_fields__
    for name in _IDENTITY_FIELDS:
        annotation = hints[name]
        assert type(None) not in typing.get_args(annotation), (
            f"`{name}` admits None, so a provider could declare no {name} at all; identity "
            "is required, and only capabilities carry a declared absence (DEC-061)."
        )
        assert fields[name].default is dataclasses.MISSING, (
            f"`{name}` carries a default, so a vertical can acquire it by omission rather "
            "than by declaring it."
        )


def test_every_capability_field_is_declared_optional() -> None:
    """Capability absence is a declared `None` (DEC-061), so every annotation unions None."""
    from remote_agents.ports import provider_descriptor

    hints = typing.get_type_hints(provider_descriptor.ProviderDescriptor)
    for name in _CAPABILITY_FIELDS:
        annotation = hints[name]
        origin = typing.get_origin(annotation)
        assert origin in (typing.Union, types.UnionType), (
            f"`{name}` is annotated `{annotation!r}`, which is not a union at all; a "
            "capability must be `<something> | None` so a host that wired nothing is legible."
        )
        assert type(None) in typing.get_args(annotation), (
            f"`{name}` is a union that does not admit None; capability absence must be a "
            "declared None, per DEC-061."
        )


def test_the_reservation_field_declares_an_empty_answer_rather_than_an_absence() -> None:
    """The third category's rule, and the argument for having one at all.

    A capability must admit `None` and an identity field must not: two opposite rules, and
    `reserved_keys` obeys neither. It is a `frozenset[str]` whose **empty value is a real
    answer** — *this provider binds no key the console would take from it* — measured off three
    providers' keybinds rather than left unstated. That is not DEC-061's absence, which is a
    host that wired nothing for a capability and says so with a `None` a frontend reads with
    `is None`.

    Forcing it into `_CAPABILITY_FIELDS` would cost two things. `frozenset()` and `None` would
    become two spellings of one answer, so every reader would have to handle both and the
    forwarding script's question ("which keys does this pane already own?") would have two empty
    answers. And it would drag the field into `tests/provider_contract/requirements.py`'s
    SUPPORTED/UNSUPPORTED/CONDITIONAL table, where the only honest row for a provider reserving
    nothing is UNSUPPORTED — turning three measurements into three skips.

    So the rule pinned here is the reservation's own: a default, because a provider that
    reserves nothing should not have to say so with ceremony, and **no `None`**, because there
    is no absence to declare.
    """
    from remote_agents.ports import provider_descriptor

    hints = typing.get_type_hints(provider_descriptor.ProviderDescriptor)
    fields = provider_descriptor.ProviderDescriptor.__dataclass_fields__
    for name in _RESERVATION_FIELDS:
        assert type(None) not in typing.get_args(hints[name]), (
            f"`{name}` admits None, so 'reserves nothing' has two spellings; a reservation's "
            "empty value is the declared answer (and not DEC-061's absence)."
        )
        default = fields[name].default
        assert default is not dataclasses.MISSING, (
            f"`{name}` is required, so every provider must restate an answer three of the four "
            "give by having nothing to bind."
        )
        assert isinstance(default, frozenset) and not default, (
            f"`{name}` defaults to {default!r}; the empty answer is what a provider that "
            "reserves nothing declares by omission."
        )


def test_the_reservation_field_is_not_read_as_a_capability() -> None:
    """`capability_fields()` drives the contract kit's requirements table; this must stay out.

    The port's predicate is structural — a capability is the field whose default is `None` — so
    a reservation stays out of it by construction rather than by a name list. This asserts the
    construction actually holds, because the cost of it silently not holding is a requirements
    row the kit would then demand for a field that has no state to declare.
    """
    from remote_agents.ports.provider_descriptor import capability_fields

    capabilities = capability_fields()
    assert set(capabilities) == set(_CAPABILITY_FIELDS), sorted(capabilities)
    for name in _RESERVATION_FIELDS:
        assert name not in capabilities
