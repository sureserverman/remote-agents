"""Claude's hook configuration: which file, which events — the machinery lives in
`adapters.agents.hook_settings` and asks this value (DEC-063)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.background_tasks import counted_tasks
from remote_agents.adapters.agents.hook_settings import _HookProvider
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource, BackgroundWork
from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge

STEP_EVENTS = {
    "PreToolUse": "tool-begins",
    "PostToolUse": "tool-ends",
    "PostToolUseFailure": "tool-ends",
    "SubagentStart": "helper-begins",
    "SubagentStop": "helper-ends",
    "Interrupt": "interrupted",
}
"""What Claude does now, heard by a command of its own (`remote_agents.step_event`), and the word
each event is told to it by.

Installed because one costs a tool call 22 ms (docs/acceptance-claude-live-steps.md); the spool's
command would cost 137. `Interrupt` is all that comes after Escape or a refused question. A host
that has not run the installer again shows no such line and loses nothing it had. Claude reads its
hooks when a session starts, so a running one gains them once it is relaunched."""

INSTALLED_EVENTS = (
    "Stop",
    "StopFailure",
    "Notification",
    "PermissionRequest",
    "UserPromptSubmit",
    "SessionStart",
    *STEP_EVENTS,
)
"""`PermissionRequest` joined 2026-09-19 (DEC-098).

It is what makes a Claude ask say what it is asking: the `Notification` this service already
installed carries the constant `Claude needs your permission` and nothing about the ask, so
every Claude `needs_answer` read identically -- 86 of them since 2026-09-01.

**Adding it means an operator MUST re-run `install-agent-hooks`, and the cost of not doing so
is not cosmetic.** `permission_prompt` left `_NOTIFICATIONS` in the same change, because on a
re-installed host it is the wordless twin of this event. A host that upgrades the service but
not its hooks therefore has neither: no `PermissionRequest` group in its settings, and no
mapping for the `Notification` that used to stand in. Its Claude approvals stop producing a
`needs_answer` **at all** -- silently, with nothing logged, until the installer is re-run.

An earlier draft of this paragraph said such a host "will go on reporting through
`Notification` alone… the pre-DEC-098 behaviour rather than a broken one". That was wrong in
the direction that matters: it describes graceful degradation where the real behaviour is the
loss of the whole approval channel, which is the one this product exists for at 3am. Two
independent reviews caught it.

**`UserPromptSubmit` joined 2026-09-24 (BL-108, DEC-104)** and starts the session's turn marker;
the hook reads the event name and never the prompt. Here, unlike `PermissionRequest`, a host
that has not re-run the installer loses nothing: with no marker the relay reads the screen alone,
as it did before. Claude reads its hooks when a session starts, so a running session gains the
marker only once it is relaunched.

**`SessionStart` joined 2026-10-30 (DEC-135)** and leaves the session's started mark, the agent's
own word that it came up, for a launch whose warnings hold the banner off the screen. Measured in
`tests/live/test_claude_session_start_hook.py`. A host that has not re-run the installer loses
nothing it had: readiness reads the screen and the conversation mark, as before.
"""

RETIRED_EVENTS = ("SessionEnd",)
"""Events this installer used to own and must still clean up after.

**Without this, dropping an event strands it for ever.** `_without_our_groups` opens by
skipping any event it does not own, so an event removed from `INSTALLED_EVENTS` stops being
inspected at all -- and our group under it is copied across untouched by *both* the install
path and the uninstall path, which share the predicate. The hook would go on firing on every
host with none of this project's tooling able to remove it, and it could not be worked around
by uninstalling first, because that would mean running the *old* uninstall before taking the
upgrade.

So the sweep is over what we own **now or ever did**, and an event leaves `INSTALLED_EVENTS`
by moving here rather than by disappearing. An entry stays until every host has run the
installer at least once since the event was dropped; there is no way for this process to know
when that is, and the cost of keeping one is a dictionary lookup per install.

`SessionEnd` was dropped 2026-08-23 (DEC-051): its record was spooled, read, deleted and then
discarded at the mapping, because there is no `ActivityKind` for it -- `ended` was retired for
reporting an exit the owner had just caused. It wrote a file per session end, in every Claude
session on the machine, that nothing ever consumed.
"""


ASK_TIMEOUT_SECONDS = 86_400
"""How long Claude lets the hook of a permission ask run: it waits there for the owner's answer.
Past Claude's own ten minutes, which a hook that waited 700 s was measured outliving with this."""

#: Claude waits for a step's hook before it runs the tool, so one that hangs is given up on soon.
_STEP_TIMEOUT_SECONDS = 5

#: Flagless: claude's hook commands predate `--provider` and a flagged reinstall would add a
#: second entry beside every existing one instead of replacing it.
PROVIDER = _HookProvider(
    "claude",
    Path(".claude/settings.json"),
    INSTALLED_EVENTS,
    RETIRED_EVENTS,
    flagless=True,
    timeouts=(
        ("PermissionRequest", ASK_TIMEOUT_SECONDS),
        *((event, _STEP_TIMEOUT_SECONDS) for event in STEP_EVENTS),
    ),
    step_events=tuple(STEP_EVENTS.items()),
)

#: What every Claude event other than an ask may keep: the field that discriminates it into a
#: kind, and one line of the agent's own words.
#:
#: The field each event discriminates on, as the installed agent actually spells them.
#:
#: Measured against `~/.local/share/claude/versions/2.1.227`, not assumed:
#: `StopFailure` carries `error`, `Notification` carries `notification_type`, and the retired
#: `SessionEnd` carried `reason`. Two of these were previously `error_type` and `end_reason`,
#: which made `limit_reached` an unreachable kind: a managed session stopping on a rate limit
#: spooled a record whose reason was `None`, and the drain dropped it as an event it could not
#: interpret. Silently, and for the one thing a phone notification is most wanted for.
#:
#: `end_reason` appears nowhere in that bundle. `error_type` appears 58 times and **never in a
#: hook payload** -- it is a telemetry key. The distinction is kept because the first draft of
#: this comment claimed both were absent, which was a `grep -c` on a binary file reporting
#: nothing and being read as zero. The conclusion is unchanged; the evidence for it was
#: overstated, and a comment that overstates its evidence is the failure this whole repair is
#: about.
#:
#: Nothing caught it because both sides were tested against each other: the spool's fixture
#: asserted `error_type` and the classifier's fixture wrote `reason="rate_limit"` directly, so
#: the two halves agreed with each other and neither was ever compared with the agent.
#: `tests/live/test_agent_activity_hooks.py` is where that comparison now lives. (Moved here
#: from `activity_spool._DISCRIMINATING_FIELDS` with the values, BL-050.)
#: `reason` was `SessionEnd`'s, and `SessionEnd` is retired (DEC-051); since BL-131 an event
#: the licence does not list writes no record at all, so a host still firing it spools nothing.
_RECORD = EventLicence(
    discriminating_fields=("error", "notification_type"),
    detail_fields=("message", "last_assistant_message"),
)


def _paused_on_background_work(document: Mapping[str, object]) -> BackgroundWork | None:
    """What Claude's own background work still runs at this `Stop`, or None where it is an end.

    Claude ends its turn while a background shell, subagent, monitor or workflow still runs,
    fires `Stop`, and wakes itself with a new turn when that work reports back. Every such pause
    used to read as "finished", so one piece of work could notify several times (the owner's
    ask, 2026-10-17). The payload's `background_tasks` lists what is still in flight, and is
    empty when nothing is: measured on Claude Code 2.1.302, a `Stop` with a `sleep` running in
    the background carried one `shell` entry, and the `Stop` after its wake-up carried `[]`.
    Measured again on 2.1.358 with a helper agent and a monitor
    (docs/acceptance-paused-turns-claude.md). A helper's own `SubagentStop` still lists the
    helper that is ending, so only the `Stop` is read.

    Of an entry only its kind is read, to be counted. An absent list is an older Claude that
    cannot say, so its `Stop` is an end, as it always was.
    `session_crons` is not consulted: a session waiting on a schedule has finished what it was
    doing, and a looping one would otherwise never say "finished".
    """
    if document.get("hook_event_name") != "Stop":
        return None
    return counted_tasks(document.get("background_tasks"))


def _sent_by_grok(document: Mapping[str, object]) -> bool:
    """Whether Grok Build, not Claude, sent this payload through the Claude-format hook.

    Grok runs the hooks in `~/.claude/settings.json` by default and names every event twice:
    Claude's spelling in `hook_event_name` and its own in `hookEventName`, a key Claude's
    payloads never carry. Measured 2026-12-07 on Grok 2.0.13: its session-end `Stop`
    (`reason: "shutdown"`) reached this hook in every pane that quit, which read as a finished
    Claude turn (`tests/fixtures/grok_migration/lifecycle.json`).
    """
    return "hookEventName" in document


#: Only the reasons that answer "why did it stop". Every other value -- authentication_failed,
#: and whatever upstream adds next -- is absent on purpose, and a `StopFailure` carrying one
#: tells only that a paused session's turn is over. (Moved here from
#: `application.activity._STOP_FAILURES`, BL-131.)
_STOP_FAILURES = MappingProxyType(
    {
        "rate_limit": ActivityKind.LIMIT_REACHED,
        # Not the same news, and not the same next move: a rate limit is waited out, an output
        # ceiling is continued from. One sentence for both told the owner the alarming one.
        "max_output_tokens": ActivityKind.OUTPUT_LIMIT,
    }
)

#: Which `Notification` types mean something this service will say out loud. (Moved here from
#: `application.activity._NOTIFICATIONS` with its history, BL-131.)
#:
#: **`permission_prompt` left on 2026-09-19 (DEC-098), on a measurement.** Every one of them
#: shares a `prompt_id` with a `PermissionRequest` for the same ask -- 3 of 3 observed, unmatched
#: set empty (`docs/acceptance-2026-09-19-ask-payloads.md`). With `PermissionRequest` installed,
#: mapping it would send a wordless twin of an ask the owner is already being told about. Its
#: whole payload was the constant `Claude needs your permission`, which the ask class says better.
#:
#: **`idle_prompt` was retired.** A sixty-second idle timer, it was carried for a while as an
#: inferred `needs_answer`; it answers "why did it stop" wrongly often enough on an agent merely
#: thinking, and when it is right one of the reported notices says the same thing.
#:
#: **`agent_needs_input` stays, measured since 2026-10-10 (BL-048).** It does not come from an
#: idle session: the 2026-09-19 drill idled 90 s for it and got `idle_prompt`. It comes from the
#: `claude agents` view, which fires it when a background session it lists changes to blocked,
#: carrying `message`, `"<label> needs your input: <needs>"`
#: (`docs/acceptance-2026-10-09-claude-agent-needs-input.md`). It is recorded under the pane that
#: runs the view, not the blocked agent, hence its lead, `AGENTS_VIEW` (DEC-037 and DEC-098 as
#: amended 2026-11-18): without it the line reads as the hosting session asking.
_NOTIFICATIONS = MappingProxyType({"agent_needs_input": ActivityKind.NEEDS_ANSWER})

AGENTS_VIEW = "from the agents view"
"""Where an `agent_needs_input` notice came from, at the front of its detail on both surfaces.

At the front because the console cuts a detail at its own width (`feed._elide`), and the label
before it can be the opening words of a long prompt. Stored in the detail, the field both
surfaces already render, so nothing new is stored (owner, 2026-11-18)."""


def _clears_a_conversation(document: Mapping[str, object]) -> bool:
    """Claude's `/clear` fires `SessionStart` with `source: clear`; a nested `claude -p` is
    `startup` (measured 2026-12-26, docs/acceptance-hook-terminal-sessions.md)."""
    return document.get("hook_event_name") == "SessionStart" and document.get("source") == "clear"


def _wait_for_the_owner(
    activity_directory: Path, session_id: str, document: Mapping[str, object]
) -> Callable[[], str | None] | None:
    """The wait of a permission ask, or None for any other event and an ask not answered here."""
    if document.get("hook_event_name") != "PermissionRequest":
        return None
    from remote_agents.adapters.agents.claude.ask_hook import WaitingHook

    waiting = WaitingHook.open(activity_directory, session_id, document)
    return None if waiting is None else waiting.wait


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            "Stop": EventLicence(
                kind=ActivityKind.COMPLETED,
                turn=TurnEdge.ENDS,
                discriminating_fields=_RECORD.discriminating_fields,
                detail_fields=_RECORD.detail_fields,
            ),
            "StopFailure": EventLicence(
                kinds_by_reason=_STOP_FAILURES,
                kind_when_paused=ActivityKind.INTERRUPTED,
                turn=TurnEdge.ENDS,
                discriminating_fields=_RECORD.discriminating_fields,
                detail_fields=_RECORD.detail_fields,
            ),
            "Notification": EventLicence(
                kinds_by_reason=_NOTIFICATIONS,
                detail_lead_by_reason=MappingProxyType({"agent_needs_input": AGENTS_VIEW}),
                discriminating_fields=_RECORD.discriminating_fields,
                detail_fields=_RECORD.detail_fields,
            ),
            # DEC-098: the tool class as the ask, and the ask's own words from `tool_input`.
            # `_RECORD`'s fields are not consulted -- an ask carries no `message` and no
            # `last_assistant_message`, and reading fields that cannot be present would only
            # obscure which one was expected.
            "PermissionRequest": EventLicence(
                kind=ActivityKind.NEEDS_ANSWER,
                ask_fields=("tool_name",),
                detail_from_tool_input=True,
            ),
            # Starts the marker; the hook reads the event name and never the prompt (DEC-104).
            "UserPromptSubmit": EventLicence(turn=TurnEdge.STARTS),
            # Shown while it lasts and never recorded.
            **{event: EventLicence(means_nothing=True) for event in STEP_EVENTS},
        }
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    reports=frozenset(
        {
            ActivityKind.COMPLETED,
            ActivityKind.PAUSED,
            ActivityKind.INTERRUPTED,
            ActivityKind.LIMIT_REACHED,
            ActivityKind.OUTPUT_LIMIT,
            ActivityKind.NEEDS_ANSWER,
        }
    ),
    paused=_paused_on_background_work,
    foreign=_sent_by_grok,
    started_event="SessionStart",
    fresh_conversation=_clears_a_conversation,
    awaits_answer=_wait_for_the_owner,
)
"""What Claude's activity hook may record (BL-050); the descriptor's `activity` is this value."""
