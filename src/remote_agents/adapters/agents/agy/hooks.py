"""Antigravity's hooks: the entry the installer owns, and what its events may record."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.agy.ask_card import card_on
from remote_agents.adapters.agents.hook_settings import _HookProvider, _NamedEntry
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource, BackgroundWork
from remote_agents.ports.current_step import CurrentStep, CurrentSteps, StepKind
from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge
from remote_agents.ports.session_identity import safe_session_id

INSTALLED_EVENTS = ("SessionStart", "PreInvocation", "PreToolUse", "Stop")

#: Antigravity waits for a handler before it goes on, so one that hangs is given up on soon.
_SECONDS = 10

PROVIDER = _HookProvider(
    "agy",
    Path(".gemini") / "config" / "hooks.json",
    INSTALLED_EVENTS,
    named_entry=_NamedEntry("remote-agents", matched_events=("PreToolUse",)),
    timeouts=tuple((event, _SECONDS) for event in INSTALLED_EVENTS),
)

#: A turn's end, by Antigravity's `terminationReason`; every other reason is `_STOPPED`.
_ENDINGS = {"NO_TOOL_CALL": "finished", "USER_CANCELED": "cancelled"}
_STOPPED = "stopped"

#: This project's own name for the `Stop` of a subagent that runs nothing any more.
_SUBAGENT_IDLE = "SubagentIdle"

#: The tools whose card this project can read, as the tokens `ask_class` knows.
_ASKS = {"run_command": "shell", "edit_file": "Edit", "write_file": "Edit", "ask_question": None}


def _model_call(payload: Mapping[str, object]) -> dict[str, object] | None:
    count = payload.get("invocationNum")
    if type(count) is not int or count < 0:
        return None
    return {"later": count > 0}


def _turn_end(payload: Mapping[str, object]) -> dict[str, object] | None:
    reason, error = payload.get("terminationReason"), payload.get("error")
    idle = payload.get("fullyIdle")
    if not isinstance(reason, str) or not isinstance(error, str) or not isinstance(idle, bool):
        return None
    ending = _ENDINGS.get(reason, _STOPPED)
    return {
        "reason": ending,
        "why": (error.strip() or reason) if ending == _STOPPED else None,
        "paused": ending == "finished" and not idle,
    }


def _tool_call(payload: Mapping[str, object]) -> dict[str, object]:
    """The tool's name, and what a card for this call would show. A file's new content is not
    among it."""
    call = payload.get("toolCall")
    name = call.get("name") if isinstance(call, Mapping) else None
    said = call.get("args") if isinstance(call, Mapping) else None
    if not isinstance(name, str):
        return {}
    if name not in _ASKS or not isinstance(said, Mapping):
        return {"tool": name}
    return {
        "tool": name,
        "tool_name": _ASKS[name],
        "tool_input": {
            "command": said.get("CommandLine"),
            "file_path": said.get("Path"),
            "questions": said.get("questions"),
        },
    }


_READERS: Mapping[str, Callable[[Mapping[str, object]], dict[str, object] | None]] = {
    "SessionStart": lambda _payload: {},
    "PreInvocation": _model_call,
    "PreToolUse": _tool_call,
    "Stop": _turn_end,
}


def _in_standard_names(payload: Mapping[str, object]) -> dict[str, object]:
    """What of a payload is read, under the spool's names; empty for one that means nothing.

    `lastUserInput`, the owner's own words, stands in every payload and is not here.
    """
    event = payload.get("hookEventName")
    conversation, root = payload.get("conversationId"), payload.get("rootConversationId")
    reader = _READERS.get(event) if isinstance(event, str) else None
    if reader is None or safe_session_id(conversation) is None or safe_session_id(root) is None:
        return {}
    read = reader(payload)
    if read is None:
        return {}
    ids = {"hook_event_name": event, "session_id": conversation, "root_session_id": root}
    if event == "Stop" and conversation != root and payload["fullyIdle"]:
        return ids | {"hook_event_name": _SUBAGENT_IDLE}
    return ids | read


#: What is read of a payload past even `longest_payload`. Antigravity sends its names in
#: alphabetical order, so the last two are there only when it was not `lastUserInput` that made it
#: long.
_BEFORE_THE_CUT = (
    "conversationId",
    "error",
    "fullyIdle",
    "invocationNum",
    "rootConversationId",
    "terminationReason",
)


def _past_the_bound(prefix: Mapping[str, object]) -> dict[str, object]:
    """A payload cut inside `lastUserInput`, or inside a tool's arguments, with no word of it.

    A subagent's `lastUserInput` is empty, so one cut there is the main conversation's. The reason
    it ended is cut off, and a turn that ended well has an empty `error`.
    """
    failed = prefix.get("error") != ""
    cut = {
        "rootConversationId": prefix.get("conversationId"),
        "terminationReason": "" if failed else "NO_TOOL_CALL",
    }
    return cut | prefix | {"error": ""}


def _by_a_subagent(fields: Mapping[str, object]) -> bool:
    """A subagent has a conversation of its own, and names the one that started it as the root."""
    return fields.get("root_session_id") != fields.get("session_id")


def _by_another(fields: Mapping[str, object], owner: str | None) -> bool:
    """A subagent, or another `agy` that the running turn started: it has a root of its own."""
    return _by_a_subagent(fields) or owner not in (None, fields.get("root_session_id"))


def _of_a_subagent(fields: Mapping[str, object]) -> bool:
    """Its turns are not the session's. Its tool calls are read: their question stands on this
    pane. So is its last end, which may be all that ends the session's pause."""
    return _by_a_subagent(fields) and fields.get("hook_event_name") not in (
        "PreToolUse",
        _SUBAGENT_IDLE,
    )


#: The tools that are no plain "using it": the step each one is.
_STEPS = {
    "run_command": StepKind.COMMAND,
    "edit_file": StepKind.FILE,
    "write_file": StepKind.FILE,
    "invoke_subagent": StepKind.HELPER,
}


def _tell_step(
    steps: CurrentSteps,
    session_id: str,
    fields: Mapping[str, object],
    owner: str | None,
    moment: datetime,
) -> None:
    """A tool call is what the session does until its model is asked again: no hook of ours hears
    a call end, and the next model call comes right after it.

    Only for the turn that runs. A helper works on after the session's own turn has ended, and no
    event of ours would take its step away then.
    """
    if owner is None or owner != fields.get("root_session_id"):
        return
    event, tool, given = (fields.get(n) for n in ("hook_event_name", "tool", "tool_input"))
    if event == "PreInvocation":
        steps.clear(session_id)
    if event != "PreToolUse":
        return
    kind = _STEPS.get(tool, StepKind.TOOL) if isinstance(tool, str) else StepKind.TOOL
    text = tool
    if _by_a_subagent(fields):
        kind = StepKind.HELPER
    if kind is StepKind.HELPER:
        text = ""
    elif kind is not StepKind.TOOL:
        said = given if isinstance(given, Mapping) else {}
        text = said.get("command" if kind is StepKind.COMMAND else "file_path")
        if kind is StepKind.FILE and isinstance(text, str):
            text = text.rsplit("/", 1)[-1]
    steps.put(session_id, CurrentStep(kind, text if isinstance(text, str) else "", moment))


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            "SessionStart": EventLicence(means_nothing=True),
            # Only a turn's first model call starts it.
            "PreInvocation": EventLicence(
                turn=TurnEdge.STARTS,
                within_turn=lambda fields: fields.get("later") is True,
                forgets_asks=True,
            ),
            # It comes for calls that ask nothing too, so it is never an ask by itself: the title
            # says when one waits, and the card says whether it is this one.
            "PreToolUse": EventLicence(
                notes_ask=True, ask_fields=("tool_name",), detail_from_tool_input=True
            ),
            "Stop": EventLicence(
                kinds_by_reason=MappingProxyType(
                    {
                        "finished": ActivityKind.COMPLETED,
                        "cancelled": ActivityKind.INTERRUPTED,
                        _STOPPED: ActivityKind.INTERRUPTED,
                    }
                ),
                turn=TurnEdge.ENDS,
                discriminating_fields=("reason",),
                detail_fields=("why",),
            ),
            # The main conversation's `Stop` came 0.4 s before this one, said that something still
            # ran, and was its last (`docs/acceptance-agy-hooks.md`, "Background work"). An end
            # that comes before it finds no pause and tells nothing: that `Stop` then has nothing
            # of the subagent's left to wait for. Antigravity does not say what runs, so the first
            # of two subagents to end finishes the pause for both, and one that ends beside a
            # command finishes it while the command runs. The command's wake then ends in a second
            # finish.
            _SUBAGENT_IDLE: EventLicence(kind=ActivityKind.COMPLETED, ends_pause=True),
        }
    ),
    source=ActivitySource.HYBRID,
    in_standard_names=_in_standard_names,
    longest_payload=4 * 1024 * 1024,
    oversized=_past_the_bound,
    prefix_fields=_BEFORE_THE_CUT,
    foreign=_of_a_subagent,
    # It says that something runs, and neither what nor how much.
    paused=lambda fields: BackgroundWork() if fields.get("paused") is True else None,
    conversation_events=("SessionStart", "PreInvocation"),
    ask_card=card_on,
    noted_aside=_by_another,
    tells_step=_tell_step,
    # A cancelled turn and a refused card tell no end, and `/clear` may come next.
    keeps_its_terminal=True,
    # Never an ask: the hook tells of calls, and the title watch of those that wait.
    reports=frozenset({ActivityKind.COMPLETED, ActivityKind.PAUSED, ActivityKind.INTERRUPTED}),
)

#: `⚑ 1 needs you · Antigravity CLI · <title>`: the number counts what waits.
ACTION_REQUIRED_TITLE = re.compile(r"^⚑ \d+ needs you · Antigravity CLI(?: ·|$)")
