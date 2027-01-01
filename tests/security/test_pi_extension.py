"""What the generated Pi extension may read, send and answer.

Pi runs this file with the owner's rights, inside every Pi session on the host. So its boundary
is checked twice: on what it sends when it is run, for payloads full of words that must not
leave, and on what its code names at all, for a payload nobody has captured yet.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from pi_extension import SECRET, run_extension, saved

from remote_agents.adapters.agents.pi.extension import extension_source
from remote_agents.adapters.agents.pi.hooks import HOOK_LICENCE
from remote_agents.adapters.agents.pi.message_route import PiMessageRoute
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome

pytestmark = pytest.mark.requires_node

#: What each report may hold (DEC-037): which event, which conversation, how a turn ended, and
#: the last words of an answer.
_LICENSED = {
    "session_start": {"hook_event_name", "session_id"},
    "agent_start": {"hook_event_name", "session_id"},
    "agent_settled": {"hook_event_name", "session_id", "reason", "detail"},
}

#: Pi's events whose handler decides something: a tool call, a prompt, the trust question.
_ANSWERED_EVENTS = (
    "project_trust",
    "tool_call",
    "tool_result",
    "user_bash",
    "input",
    "context",
    "before_agent_start",
    "before_provider_request",
    "session_before_switch",
    "session_before_fork",
    "session_before_compact",
    "ui_prompt_start",
)
#: What Pi's payloads and context hold that nothing here may name.
_UNLICENSED_NAMES = (
    "errorMessage",
    "arguments",
    "toolCall",
    "toolResult",
    "thinking",
    "previousSessionFile",
    "getBranch",
    "getCwd",
    ".cwd",
    "getSessionName",
    "getSystemPrompt",
    ".model",
    "modelRegistry",
    "sendMessage",
    "expandPromptTemplates",
    "setModel",
    ".compact",
    "exec(",
    "edits",
    "newText",
    "oldText",
    "result",
    "isError",
    "durationMs",
)


def _code(source: str) -> str:
    return re.sub(r"^\s*//.*$", "", source, flags=re.MULTILINE)


CODE = _code(extension_source(["/opt/venv/bin/python", "-m", "remote_agents"]))


def _full_of_secrets(tmp_path: Path) -> list[dict]:
    """A turn whose every unlicensed field holds the sentinel, the answer's words aside."""
    written = tmp_path / "session.jsonl"
    written.touch()
    steps = [
        saved("session_start_resume", session_file=written),
        saved("agent_start"),
        saved("agent_end_after_a_command"),
        saved("agent_settled"),
    ]
    for step in steps:
        step["event"] |= {"cwd": SECRET, "prompt": SECRET, "previousSessionFile": SECRET}
        for message in step["event"].get("messages", []):
            if message is not step["event"]["messages"][-1]:
                message["content"] = [{"type": "text", "text": SECRET}]
            else:
                message["content"].insert(0, {"type": "thinking", "thinking": SECRET})
                message |= {"errorMessage": SECRET, "model": SECRET}
    return steps


def _beyond_the_licence(reports: list[dict]) -> list[str]:
    return [
        field
        for report in reports
        for field in report.keys() - _LICENSED.get(report["hook_event_name"], set())
    ]


def test_the_events_checked_here_are_the_licensed_ones() -> None:
    assert set(_LICENSED) == set(HOOK_LICENCE.events)


def test_it_sends_the_licensed_fields_and_nobody_elses_words(tmp_path: Path) -> None:
    reports = run_extension(tmp_path, _full_of_secrets(tmp_path)).reports

    assert [report["hook_event_name"] for report in reports] == list(_LICENSED)
    assert _beyond_the_licence(reports) == []
    assert SECRET not in json.dumps(reports)


def test_a_turn_that_ends_on_a_commands_output_does_not_send_it(tmp_path: Path) -> None:
    steps = _full_of_secrets(tmp_path)
    output = {"role": "toolResult", "content": [{"type": "text", "text": SECRET}]}
    steps[2]["event"]["messages"].append(output)

    reports = run_extension(tmp_path, steps).reports

    assert reports[-1]["reason"] == "finished"
    assert SECRET not in json.dumps(reports)


def test_the_check_above_sees_a_field_added_to_a_report(tmp_path: Path) -> None:
    edit = ('hook_event_name: "agent_start",', 'hook_event_name: "agent_start", cwd: ctx.cwd,')

    reports = run_extension(tmp_path, _full_of_secrets(tmp_path), edit=edit).reports

    assert _beyond_the_licence(reports) == ["cwd"]
    assert SECRET in json.dumps(reports)


def test_the_figures_it_leaves_are_five_numbers_and_nothing_else(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir(mode=0o700)
    said = {"tokens": 1280, "contextWindow": 128_000, "percent": 1.0, "model": SECRET}
    cost = {"total": 1.84, "input": SECRET}
    used = {"input": 412, "output": 38, "cacheWrite": 0, "cost": cost, "model": SECRET}
    answer = {"role": "assistant", "content": [{"type": "text", "text": SECRET}], "usage": used}
    entries = [
        {"type": "message", "id": SECRET, "message": answer},
        {"type": "compaction", "summary": SECRET, "usage": used},
    ]
    held = {"usage": said, "entries": entries}
    steps = [held, *_full_of_secrets(tmp_path), {"look": True}]

    (left,) = run_extension(tmp_path, steps, inbox=inbox).looks

    figures = json.loads(left["context"])
    assert figures == {
        "tokens": 1280,
        "window": 128_000,
        "input": 824,
        "output": 76,
        "cost": 3.68,
    }
    assert {type(figure) for figure in figures.values()} == {int, float}
    assert SECRET not in json.dumps(left)


def test_no_handler_answers_pi(tmp_path: Path) -> None:
    ran = run_extension(tmp_path, _full_of_secrets(tmp_path))

    assert ran.returned == ["nothing"] * 4


def test_it_listens_to_no_event_whose_handler_decides_something() -> None:
    named = set(re.findall(r'^  on\("(\w+)"', CODE, re.MULTILINE))

    assert CODE.count("pi.on(") == 1, "a handler is given to Pi past the wrapper"
    assert named == {
        "session_start",
        "session_shutdown",
        "message_start",
        "agent_start",
        "agent_end",
        "agent_settled",
        "turn_end",
        "tool_execution_start",
        "tool_execution_end",
        "session_compact",
        "session_tree",
        "model_select",
    }
    assert not [event for event in _ANSWERED_EVENTS if f'"{event}"' in CODE]


def test_it_asks_pi_for_two_things_and_reads_six() -> None:
    """It may listen, and hand over a message of the service's. Nothing else of Pi's is used.

    What it reads is what Pi says of itself: of the context, two numbers.
    """
    assert set(re.findall(r"\bpi\s*(?:\?\.|\.|\[)\s*(\w*)", CODE)) == {"on", "sendUserMessage"}
    assert re.findall(r"pi\.sendUserMessage\((.*)\);", CODE) == [
        'text, { deliverAs: "steer" }',
        "text",
    ]
    assert CODE.count("sendUserMessage") == 2 and CODE.count("deliverAs") == 1
    assert set(re.findall(r"\bctx\s*(?:\?\.|\.|\[)\s*(\w*)", CODE)) == {
        "getContextUsage",
        "hasPendingMessages",
        "isIdle",
        "mode",
        "sessionManager",
        "signal",
    }


def _entry_reads(code: str) -> tuple[set[str], int]:
    """What is read of the conversation's entries, and how often they are asked for at all."""
    counted = code[code.index("function spent(") : code.index("export default function")]
    return set(re.findall(r"\.(\w+)", counted)), code.count("getEntries")


def test_of_the_conversation_only_what_each_request_used_is_read() -> None:
    fields, asked = _entry_reads(CODE)

    assert asked == 1 and "spent(ctx.sessionManager.getEntries())" in CODE
    assert fields == {
        *("message", "usage", "input", "cacheWrite", "output", "cost", "total"),
        *("isSafeInteger", "isFinite"),
    }
    assert set(re.findall(r"\bsessionManager\.(\w+)", CODE)) == {
        "getSessionId",
        "getSessionFile",
        "getEntries",
    }


@pytest.mark.parametrize("instead", ["entry.message?.content", "entry.summary"])
def test_the_check_above_sees_words_read_of_an_entry(instead: str) -> None:
    assert CODE.count("entry.usage") == 1
    assert _entry_reads(CODE.replace("entry.usage", instead)) != _entry_reads(CODE)


def test_its_code_names_nothing_it_may_not_read() -> None:
    assert "stopReason" in CODE, "the comments were stripped with the code"
    named = CODE.replace("event.toolCallId", "")  # a tool's id, and not a part of a message
    assert [name for name in _UNLICENSED_NAMES if name in named] == []


#: What is read of a tool Pi runs, and of its arguments (docs/acceptance-pi-live-steps.md).
_TOOL_FIELDS = {"toolCallId", "toolName", "args"}
_ARGUMENTS = {"command", "path"}


def _tool_reads(code: str) -> tuple[set[str], set[str], list[str]]:
    """The fields read of a tool and of its arguments, and every other use of either word."""
    steps = code[code.index("function doing(") : code.index("function outcome(")]
    steps += code[code.index('on("tool_execution_start"') : code.index('on("agent_end"')]
    whole = [
        line.strip()
        for line in steps.splitlines()
        if re.search(r"\b(event|given|args)\b(?!\.\w)", line)
    ]
    return (
        set(re.findall(r"\bevent\.(\w+)", steps)),
        set(re.findall(r"\bgiven\.(\w+)", steps)),
        whole,
    )


def test_of_a_tools_arguments_only_the_command_and_the_path_are_read() -> None:
    fields, arguments, whole = _tool_reads(CODE)

    assert fields == _TOOL_FIELDS
    assert arguments == _ARGUMENTS
    assert whole == [
        "function doing(tool, given) {",
        'on("tool_execution_start", (event) => {',
        "const said = doing(event.toolName, event.args ?? {});",
        'on("tool_execution_end", (event) => {',
    ]


@pytest.mark.parametrize(
    ("said", "instead"),
    [
        ("given.command", "given.content"),
        ("given.path", "given[key]"),
        ("event.args ?? {}", "event"),
    ],
)
def test_the_check_above_sees_another_argument_read(said: str, instead: str) -> None:
    assert said in CODE
    assert _tool_reads(CODE.replace(said, instead, 1)) != _tool_reads(CODE)


def test_the_session_is_read_from_the_environment_and_never_written_into_the_file() -> None:
    assert 'const SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID";' in CODE
    assert 'const INBOX_VARIABLE = "REMOTE_AGENTS_MESSAGE_INBOX";' in CODE
    named = re.findall(r"process\.env(.{0,20})", CODE)
    assert sorted(each.partition("]")[0] for each in named) == [
        "[INBOX_VARIABLE",
        "[SESSION_VARIABLE",
    ]


def test_the_command_is_run_as_words_and_through_no_shell() -> None:
    hostile = ["/opt/my venv/bin/python", "-m", 'a"; process.exit(1); //', "$(id)", "</script>"]
    (line,) = re.findall(r"^const COMMAND = (.*);$", extension_source(hostile), re.MULTILINE)

    assert json.loads(line) == hostile
    assert "shell" not in CODE
    assert re.findall(r'from "(.+?)"', CODE) == [
        "node:child_process",
        "node:fs",
        "node:path",
    ]


async def test_the_real_extension_takes_a_message_and_no_word_of_it_stays(
    tmp_path: Path,
) -> None:
    inboxes = MessageInboxes(tmp_path / "activity" / "pi-inbox")
    session = SessionId.new()
    folder = inboxes.make(session)
    assert folder is not None
    route = PiMessageRoute(inboxes)
    steps = [saved("session_start_startup"), {"wait": 2500}]
    pi = asyncio.create_task(asyncio.to_thread(run_extension, tmp_path, steps, inbox=folder))
    while not (await route.ready(session)).is_ready:
        if pi.done():
            pytest.fail(f"it ended before it was ready: {await pi}")  # or skips, with no node
        await asyncio.sleep(0.02)

    delivery = await route.send(session, SECRET, token="a" * 32)

    assert delivery == PromptDelivery(PromptOutcome.SENT)
    kept = [path for path in inboxes.directory.rglob("*") if path.is_file()]
    assert [path.name for path in kept] == ["ready"]
    assert SECRET not in kept[0].read_text(encoding="utf-8")
    assert (await pi).sent == [[SECRET]]
