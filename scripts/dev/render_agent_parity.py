#!/usr/bin/env python3
"""Render `docs/agent-parity.md`: what each agent can do here, read off the provider registry.

    uv run --locked python scripts/dev/render_agent_parity.py --write

A row is one thing the owner can do, and answers from the descriptor's own fields, so a changed
descriptor changes the page. A "no" is written here only as its reason (`GAPS`), which names a
decision or an open backlog entry; `tests/contract/test_agent_parity_matrix.py` holds the page to
this output, and each reason to the registers.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.application.session_views import PASTED
from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.ask_answer import AskAnswerContext, AskAnswers, NoForms
from remote_agents.ports.message_route import MessageRouteContext
from remote_agents.ports.prompt_rules import takes_commands
from remote_agents.ports.provider_descriptor import InterruptKey, ProviderDescriptor

PAGE = Path(__file__).resolve().parents[2] / "docs" / "agent-parity.md"


@dataclass(frozen=True)
class Row:
    """One capability: how an agent has it, in words, or None when it does not."""

    title: str
    #: The descriptor fields the answer is read from.
    fields: tuple[str, ...]
    how: Callable[[ProviderDescriptor], str | None]


def _permissions(agent: ProviderDescriptor) -> str | None:
    if not agent.permission_presets:
        return None
    if agent.launch_permissions is not None:
        return "yes, as a launch argument"
    if agent.server_permissions is not None:
        return "yes, set on its server before the pane opens"
    return "yes, set on its daemon after launch" if agent.thread_permissions else None


def _live_mode(agent: ProviderDescriptor) -> str | None:
    if agent.live_permissions is None:
        return None
    if agent.loaded_threads is not None:
        return "yes, through its daemon, on the conversation the pane shows"
    if agent.thread_permissions is not None:
        return "yes, through its daemon"
    if agent.runtime is not None:
        return "yes, through its server"
    return "yes, by guarded Shift+Tab steps"


def _preset(preset: PermissionPreset) -> Callable[[ProviderDescriptor], str | None]:
    return lambda agent: "yes" if preset in (agent.permission_presets or ()) else None


def _model_defaults(agent: ProviderDescriptor) -> str | None:
    declared = agent.model_defaults
    if declared is None:
        return None
    if declared.way is ModelDefaultWay.LAUNCH:
        return "yes, as a launch argument"
    return "yes, told after launch"


def _interrupt(agent: ProviderDescriptor) -> str | None:
    if isinstance(agent.turn_interrupt, InterruptKey):
        return f"yes, with `{agent.turn_interrupt.key}` in its pane"
    if agent.turn_interrupt is not None:
        return "yes, through its daemon"
    return "yes, through its server" if agent.interrupts else None


def _interrupt_family(agent: ProviderDescriptor) -> str | None:
    if agent.runtime is None or agent.runtime.control is None:
        return None
    return "yes, with Interrupt all (drops queued messages)"


def _commands(agent: ProviderDescriptor) -> str | None:
    return "yes" if agent.composer is not None and takes_commands(agent.composer) else None


def _notices(agent: ProviderDescriptor) -> str | None:
    if agent.hooks is None or agent.activity is None:
        return None
    heard = ["its hooks"]
    if agent.thread_watch is not None:
        heard.append("its daemon")
    if agent.action_required_title is not None:
        heard.append("its pane's title")
    *first, last = heard
    told = f"yes, from {', '.join(first)} and {last}" if first else f"yes, from {last}"
    if agent.activity.paused is not None or agent.thread_watch is not None:
        told += "; says when it paused on its own work"
    if agent.standing_card is not None:
        told += "; a helper's waiting card alerts once"
    return told


def _step(agent: ProviderDescriptor) -> str | None:
    return f"yes, from {agent.step_source}" if agent.step_source else None


def _answers(agent: ProviderDescriptor) -> str | None:
    if agent.ask_answers is not None:
        return f"yes, for {_way(agent).asks}"
    return "yes" if agent.runtime is not None and agent.runtime.control is not None else None


def _questions(agent: ProviderDescriptor) -> str | None:
    if agent.ask_answers is not None:
        return None if isinstance(_way(agent), NoForms) else "yes"
    return "yes" if agent.runtime is not None and agent.runtime.control is not None else None


def _way(agent: ProviderDescriptor) -> AskAnswers:
    """Its way to answer, built over nothing: only what it declares is read."""
    return agent.ask_answers(AskAnswerContext(Path(), _unread, None, _unread))


#: Whose usage reader is told the context by the agent itself, with the screen as the fallback.
_REPORT_THEIR_CONTEXT = ("pi",)


def _context(agent: ProviderDescriptor) -> str | None:
    if str(agent.profile_id) in _REPORT_THEIR_CONTEXT:
        return "yes, reported by this project's extension, or off its screen"
    if agent.context_screen is not None:
        return "yes, off its screen"
    return "yes, from its own files" if agent.usage is not None else None


#: What each agent states of a session's use, which its usage reader passes on (DEC-233).
_STATE_THEIR_SPEND = {
    "claude": "yes, tokens and an estimated cost",
    "codex": "yes, tokens; it states no cost",
    "opencode": "yes, tokens and cost",
    "pi": "yes, tokens and cost",
}


def _spend(agent: ProviderDescriptor) -> str | None:
    return None if agent.usage is None else _STATE_THEIR_SPEND.get(str(agent.profile_id))


def _last_answer(agent: ProviderDescriptor) -> str:
    return "yes, its own words" if agent.last_answer else "its pane's screen instead"


#: Whose usage reader is a constant "not reported", with no source to switch on instead.
_PUBLISH_NO_LIMITS = ("pi",)


def _limits(agent: ProviderDescriptor) -> str | None:
    if agent.usage is None or str(agent.profile_id) in _PUBLISH_NO_LIMITS:
        return None
    return "yes, always" if agent.limits_source is None else "yes, from the source set in Settings"


def _remote(agent: ProviderDescriptor) -> str | None:
    paired = agent.runtime is not None and agent.runtime.host_pairing is not None
    switch = agent.remote_control
    phones = switch is not None and switch.requests is not None
    ways = (
        (switch is not None and not phones, "one switch for this computer"),
        (phones, "one switch for this computer, where a phone that asks to pair is answered too"),
        (agent.remote_control_default is not None, "per session, with a default in Settings"),
        (paired, "by pairing this computer"),
    )
    named = ", and ".join(words for declared, words in ways if declared)
    return f"yes, {named}" if named else None


def _turns(agent: ProviderDescriptor) -> str:
    if agent.daemon is not None:
        return "in its shared daemon"
    return "in its pane" if agent.runtime is None else "on its server"


def _message(agent: ProviderDescriptor) -> str | None:
    if agent.message_route is None:
        return f"yes, {PASTED}" if agent.composer else None
    # A route built over nothing: only its words are read.
    nothing = MessageRouteContext(Path(), _unread, {}, _unread, _unread)
    return f"yes, {agent.message_route(nothing).words}"


def _mid_turn(agent: ProviderDescriptor) -> str | None:
    if agent.message_route is None:
        return None
    nothing = MessageRouteContext(Path(), _unread, {}, _unread, _unread)
    return "yes" if agent.message_route(nothing).steers else None


async def _unread(_session_id: object) -> None:
    raise AssertionError("the page asks no session")


def _has(field: str, words: str = "yes") -> Callable[[ProviderDescriptor], str | None]:
    return lambda agent: words if getattr(agent, field) else None


def _nobody(_agent: ProviderDescriptor) -> None:
    """Nothing in the project offers this for any agent, so no field declares it."""


ROWS = (
    Row("Start a session, and resume an earlier one", ("sessions",), _has("sessions")),
    Row(
        "Checked before a restart resumes it that its conversation still exists",
        ("confirm_resume",),
        _has("confirm_resume"),
    ),
    Row(
        "Choose its permissions at launch",
        ("permission_presets", "launch_permissions", "server_permissions", "thread_permissions"),
        _permissions,
    ),
    Row(
        'The "Approve for me" choice',
        ("permission_presets",),
        _preset(PermissionPreset.APPROVE_FOR_ME),
    ),
    Row('An "edits without asking" choice', (), _nobody),
    Row(
        "Change its permission mode mid-session",
        ("live_permissions", "loaded_threads"),
        _live_mode,
    ),
    Row("Set its model and effort", ("model_defaults",), _model_defaults),
    Row("Send it a message", ("composer", "message_route"), _message),
    Row("Send a message into a running turn", ("message_route",), _mid_turn),
    Row("Send it a `/` command", ("composer",), _commands),
    Row("Compact it without a command", ("compact",), _has("compact")),
    Row("Interrupt a running turn, session kept", ("turn_interrupt", "runtime"), _interrupt),
    Row(
        "Interrupt a running turn together with its subagents",
        ("runtime",),
        _interrupt_family,
    ),
    Row(
        "Told when it finishes or asks",
        ("hooks", "activity", "action_required_title", "thread_watch", "standing_card"),
        _notices,
    ),
    Row("Shows what it is doing now", ("step_source",), _step),
    Row("Says when it was last active", ("telemetry",), _has("telemetry")),
    Row("Answer its permission question from the bot", ("runtime", "ask_answers"), _answers),
    Row(
        "Answer a question of its own, with its options",
        ("runtime", "ask_answers"),
        _questions,
    ),
    Row("Answer its folder-trust question", ("trust_dialog",), _has("trust_dialog")),
    Row("See how full its context is", ("usage", "context_screen"), _context),
    Row("Shows what it used", ("usage",), _spend),
    Row("Last answer on the bot", ("last_answer",), _last_answer),
    Row("See its account's limits", ("usage", "limits_source"), _limits),
    Row(
        "A provider's key it stores can fill that provider's own limits row",
        ("key_store",),
        _has("key_store"),
    ),
    Row("A usage limit is read off its screen", ("limit_screen",), _has("limit_screen")),
    Row("Roll a plan over to a fresh session", ("adopt_template",), _has("adopt_template")),
    Row("Roll over with a note", ("note_rollover",), _has("note_rollover")),
    Row(
        "Reach it from its maker's own app",
        ("remote_control", "remote_control_default", "runtime"),
        _remote,
    ),
    Row("Where its turns run", ("daemon", "runtime"), _turns),
    Row("A new version's screens are checked", ("screen_check",), _has("screen_check")),
    Row("The program in its pane is verified before keys", ("program",), _has("program")),
)

_ALL = ("claude", "codex", "opencode", "cursor-agent", "pi", "agy")
#: The agents with permission modes.
_MODES = ("claude", "codex", "opencode", "cursor-agent", "agy")
#: The agents whose command has only ever named one program.
_ONE_PROGRAM = ("claude", "codex", "opencode", "pi", "agy")
#: (row, agents) -> the decision or open backlog entry that explains the "no", and its reason.
GAPS: dict[tuple[str, tuple[str, ...]], tuple[str, str]] = {
    ("Checked before a restart resumes it that its conversation still exists", _ONE_PROGRAM): (
        "DEC-127",
        "The check exists because Grok took over the `cursor-agent` command, and an old id could "
        "belong to the program before it. No other agent's command changed hands.",
    ),
    ("The program in its pane is verified before keys", _ONE_PROGRAM): (
        "DEC-177",
        "Only `cursor-agent` has named two different programs. The others are known by their own "
        "command.",
    ),
    ('The "Approve for me" choice', ("opencode",)): (
        "BL-176",
        "OpenCode has no rule that lets something review a request for you.",
    ),
    ('The "Approve for me" choice', ("agy",)): (
        "DEC-191",
        "It needs Antigravity's own sandbox, which this computer refuses. Antigravity then asks "
        "instead, and does not say so.",
    ),
    ('An "edits without asking" choice', _MODES): (
        "DEC-201",
        "The owner does not want it. It would be a fifth choice beside four.",
    ),
    (
        "Interrupt a running turn together with its subagents",
        ("claude", "codex", "cursor-agent", "pi", "agy"),
    ): (
        "DEC-203",
        "Only OpenCode declares a control that can end a session with its subagents; the others "
        "have no family to interrupt.",
    ),
    ("Change its permission mode mid-session", ("agy",)): (
        "BL-174",
        "Its `/config` and `/permissions` pages save a change to its own settings, which this "
        "project never writes (DEC-196); change it in the pane.",
    ),
    ("Shows what it is doing now", ("cursor-agent",)): (
        "BL-251",
        "Whether Grok tells a hook of each tool call, and what that costs it, was not measured.",
    ),
    ("Says when it was last active", ("codex", "opencode", "cursor-agent", "pi", "agy")): (
        "DEC-235",
        "The service takes in Claude's own export and no other agent's.",
    ),
    ("Send a message into a running turn", ("claude", "cursor-agent", "agy")): (
        "DEC-218",
        "It has no way in but its pane, so the message waits for the end of the turn.",
    ),
    ("Compact it without a command", ("claude", "cursor-agent", "agy")): (
        "DEC-219",
        "It has no such call but in its pane. Send its own `/` command instead.",
    ),
    ("Compact it without a command", ("pi",)): (
        "DEC-217",
        "This project's extension only reports and delivers messages. Send `/compact` instead.",
    ),
    ("Send it a `/` command", ("opencode",)): (
        "DEC-176",
        "Its command menu cannot be read well enough to know what `Enter` would run.",
    ),
    ("Answer its folder-trust question", ("opencode",)): (
        "DEC-079",
        "OpenCode asks no such question.",
    ),
    ("Shows what it used", ("cursor-agent", "agy")): (
        "DEC-233",
        "It states no tokens and no cost of a session.",
    ),
    (
        "A provider's key it stores can fill that provider's own limits row",
        ("claude", "codex", "cursor-agent", "agy"),
    ): (
        "DEC-200",
        "Only the keys OpenCode and Pi store are read. "
        "Each agent's own plan has a row whatever it stores.",
    ),
    ("A usage limit is read off its screen", ("opencode",)): (
        "DEC-107",
        "A limit is read only from words that were measured, and OpenCode's were not.",
    ),
    ("A usage limit is read off its screen", ("cursor-agent",)): (
        "BL-112",
        "Grok's words at a limit have not been seen yet.",
    ),
    **{
        (title, ("pi",)): (
            "DEC-193",
            "Pi has no permission modes. A session runs with the access Pi gives.",
        )
        for title in (
            "Choose its permissions at launch",
            'The "Approve for me" choice',
            'An "edits without asking" choice',
            "Change its permission mode mid-session",
        )
    },
    ("Answer its permission question from the bot", ("pi",)): (
        "DEC-193",
        "Pi asks for no permission.",
    ),
    ("Answer a question of its own, with its options", ("claude", "cursor-agent", "agy")): (
        "DEC-192",
        "Its hook or its card takes Allow or Deny and no option. Pick one in the pane.",
    ),
    ("Answer a question of its own, with its options", ("pi",)): (
        "DEC-217",
        "This project's extension only reports and delivers messages.",
    ),
    ("See its account's limits", ("pi",)): (
        "DEC-193",
        "Pi publishes none. It runs on whichever provider you log in to.",
    ),
    ("A usage limit is read off its screen", ("pi",)): (
        "BL-184",
        "The words differ by provider, and none have been seen yet.",
    ),
    ("Reach it from its maker's own app", ("pi",)): (
        "DEC-193",
        "Pi has no such app.",
    ),
    ("A usage limit is read off its screen", ("agy",)): (
        "BL-188",
        "Antigravity's words at a limit have not been seen yet.",
    ),
    ("Roll over with a note", ("agy",)): (
        "BL-186",
        "Antigravity has not been measured writing a note, or going on from one.",
    ),
    ("A new version's screens are checked", ("agy",)): (
        "DEC-196",
        "The check runs in an empty home, and there Antigravity stops at terms that only you can "
        "accept.",
    ),
}


def gap(title: str, profile: str) -> tuple[str, str] | None:
    """The reason for one "no", or None when nobody has written it."""
    found = [why for (row, agents), why in GAPS.items() if row == title and profile in agents]
    return found[0] if found else None


def render() -> str:
    agents = provider_descriptors()
    lines = [
        "# What each agent can do here",
        "",
        "Generated from the provider registry; do not edit it by hand. After a change, run",
        "`uv run --locked python scripts/dev/render_agent_parity.py --write`.",
        "",
        "Each **no** names the decision (`DEC`) or open backlog entry (`BL`) that explains it. The",
        "reasons are below the table.",
        "",
        "| | " + " | ".join(agent.name for agent in agents) + " |",
        "|---" * (len(agents) + 1) + "|",
    ]
    for row in ROWS:
        cells = []
        for agent in agents:
            how = row.how(agent)
            if how is None:
                why = gap(row.title, str(agent.profile_id))
                how = "**no** (no reason written)" if why is None else f"**no** ({why[0]})"
            cells.append(how)
        lines.append(f"| {row.title} | " + " | ".join(cells) + " |")
    lines += ["", "## Why not", ""]
    names = {str(agent.profile_id): agent.name for agent in agents}
    order = [row.title for row in ROWS]
    for (title, profiles), (reference, reason) in sorted(
        GAPS.items(), key=lambda written: order.index(written[0][0])
    ):
        everyone = len(profiles) == len(names)
        who = "every agent" if everyone else ", ".join(names[profile] for profile in profiles)
        lines.append(f"- **{title}** ({who}): {reason} {reference}.")
    return "\n".join(lines) + "\n"


def main(arguments: list[str]) -> int:
    if arguments == ["--write"]:
        PAGE.write_text(render(), encoding="utf-8")
        return 0
    if arguments:
        print("usage: render_agent_parity.py [--write]", file=sys.stderr)
        return 2
    sys.stdout.write(render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
