"""The generated OpenCode plugin, swept as a security artifact rather than as behavior.

`tests/provider_contract/per_provider/test_opencode_plugin.py` drives the file under a real
`node` and asserts what it delivers. That is the stronger evidence and it is not the same claim
as this one: a behavioral test says *these payloads* produced no leak, while this says the
generated code **never names** the fields that could produce one, for any payload including the
ones nobody has captured yet.

The sweep is over the code with its comments removed, which is load-bearing rather than tidy:
the file's own header names every forbidden field, deliberately, so that a reader knows what was
excluded and why. A grep over the raw text would therefore match the documentation of the rule
and never the breach of it — the shape of a detector that cannot fail.

Vacuity is the failure this file is built against, in the same way
`test_generated_artifacts.py` is: the stripper is proved to leave real code behind, and the
detector is turned on a deliberately poisoned source to prove it fires.
"""

from __future__ import annotations

import re

import pytest

from remote_agents.adapters.agents.opencode.plugin import (
    PLUGIN_MARKER,
    PLUGIN_RELATIVE_PATH,
    plugin_source,
)

#: What the acceptance document refuses by name. Two of them hold the literal command the owner
#: was asked to approve; `always` is a glob over commands; the rest are provider identifiers
#: this project has no use for and no licence to keep.
#:
#: `sessionID` left this list on 2026-11-19 with the licence's amendment (BL-134, DEC-076 as
#: amended): `session.idle` may read `properties.sessionID`, OpenCode's own id, for the
#: conversation mark. It is licensed there and nowhere else, which
#: `test_the_one_licensed_session_id_is_read_only_at_session_idle` holds.
_UNLICENSED_FIELDS = ("patterns", "metadata", "always", "tool", "requestID", "reply")

#: The subset the generated file's own header names, and the reason the raw text cannot be the
#: sweep. Narrower than the list above on purpose: `sessionID`, `requestID` and `reply` belong to
#: events the plugin drops without discussing, so its comments have no occasion to name them.
_NAMED_IN_THE_HEADER = ("patterns", "metadata", "always", "tool")

_COMMAND = ["/opt/venv/bin/python", "-m", "remote_agents", "agent-event", "--provider", "opencode"]

_LINE_COMMENT = re.compile(r"^\s*//.*$", re.MULTILINE)


def _code(source: str) -> str:
    """The generated source with its line comments removed."""
    return _LINE_COMMENT.sub("", source)


def test_the_comment_stripper_leaves_the_code_behind() -> None:
    """A stripper that emptied the file would make every sweep below pass vacuously."""
    code = _code(plugin_source(_COMMAND))

    assert "spawn" in code
    assert "session.idle" in code
    assert "permission.asked" in code
    assert "REMOTE_AGENTS_SESSION_ID" in code
    assert len(code.strip()) > 500


def test_the_stripper_removes_the_header_that_names_the_forbidden_fields() -> None:
    """The comments really do name them, which is why the raw text cannot be the sweep."""
    source = plugin_source(_COMMAND)

    assert all(field in source for field in _NAMED_IN_THE_HEADER)
    assert PLUGIN_MARKER in source
    assert PLUGIN_MARKER not in _code(source)


def test_no_unlicensed_field_is_named_in_the_generated_code() -> None:
    """For any payload, including shapes nobody has captured: the code cannot read what it
    never names."""
    code = _without_step_names(_code(plugin_source(_COMMAND)))

    assert _NAMED_IN_THE_HEADER, "the header subset emptied, so the test above proves nothing"
    for field in _UNLICENSED_FIELDS:
        assert field not in code, (
            f"the generated plugin names {field!r}, which "
            "docs/acceptance-2026-09-06-opencode-activity.md refuses"
        )


#: The four events of a call, and the kind of a step, hold the word `tool` and read no such field.
_STEP_NAMES = (
    '"session.tool.input.started"',
    '"session.tool.called"',
    '"session.tool.success"',
    '"session.tool.failed"',
    'kind: "tool"',
    'startsWith("session.tool.")',
)


def _without_step_names(code: str) -> str:
    for name in _STEP_NAMES:
        assert name in code, f"{name} is not in the generated code, so excusing it hides nothing"
        code = code.replace(name, "")
    return code


#: What a call is given (docs/acceptance-opencode-live-steps.md), of which one key is read for each
#: tool: the one that names its command or its file. A patch names its files on lines of its text,
#: and `patchedFiles` takes those lines alone. The rest is the agent's own text or the owner's.
_INPUT_FIELDS = {"command", "path", "patchText"}
_CALL_FIELDS = {"id", "assistantMessageID", "name", "input"}
_PRIVATE_INPUT = ("content", "oldString", "newString", "prompt", "description:")


def _step_code(code: str) -> str:
    start = code.index("const doing = (")
    return code[start : code.index("const consume = ", start)]


def _step_reads(code: str) -> tuple[set[str], set[str], list[str]]:
    """The fields read of a call and of its input, and every other use of either word."""
    steps = _step_code(_without_step_names(code))
    whole = [
        line.strip()
        for line in steps.splitlines()
        if re.search(r"\b(data|input|given)\b(?!\.\w)", line)
    ]
    read = set(re.findall(r"\bgiven\.(\w+)", steps)) | set(re.findall(r"\binput\.(\w+)", steps))
    return set(re.findall(r"\bdata\.(\w+)", steps)), read, whole


def test_of_a_calls_input_only_the_command_and_the_path_are_read() -> None:
    code = _code(plugin_source(_COMMAND))
    call, given, whole = _step_reads(code)

    assert call == _CALL_FIELDS
    assert given == _INPUT_FIELDS
    assert whole == [
        "const doing = (name, input) => {",
        "const given = input || {};",
        "const data = event.data;",
        "const said = doing(STEPS.names.get(call), data.input);",
    ]
    for field in _PRIVATE_INPUT:
        assert field not in code


def test_of_a_patch_only_the_names_of_its_files_are_taken() -> None:
    code = _code(plugin_source(_COMMAND))

    assert code.count("patchText") == 1
    assert "text: patchedFiles(given.patchText)" in code


@pytest.mark.parametrize(
    ("said", "instead"),
    [
        ("given.command", "given.oldString"),
        ("given.path", "given[key]"),
        ("data.name", "data.output"),
        ("given.command", "JSON.stringify(input)"),
    ],
)
def test_the_input_sweep_fires_on_a_read_it_must_catch(said: str, instead: str) -> None:
    code = _code(plugin_source(_COMMAND))
    poisoned = code.replace(said, instead, 1)

    assert poisoned != code, "the poison found nothing to replace, so it proves nothing"
    assert _step_reads(poisoned) != _step_reads(code)


def _session_idle_branch(code: str) -> str:
    """The generated handler's `session.idle` branch: from its test to the next event test."""
    start = code.index('if (type === "session.idle")')
    following = code.find("if (type ===", start + 1)
    return code[start:] if following == -1 else code[start:following]


def test_the_one_licensed_session_id_is_read_only_at_its_two_admitted_places() -> None:
    """`sessionID` is licensed twice: on v1's `session.idle` branch, and once in the v2 guard
    that drops every event whose conversation is not a managed session's. Named anywhere else --
    reading a `permission.asked` payload's session, say -- is the widening the licence still
    refuses."""
    code = _code(plugin_source(_COMMAND))

    legacy, current = code.split("export default {")
    assert legacy.count("sessionID") == 1
    # Three reads, all in `sessionOf`: the top-level id every admitted event carries, the one a
    # form carries inside `form`, and the one a job carries inside `info`. The guard calls
    # `sessionOf` rather than reading any of them.
    assert current.count("sessionID") == 3
    assert "return data.form && data.form.sessionID;" in current
    assert "return data.info && data.info.sessionID;" in current
    assert "return data.sessionID;" in current
    assert current.count("sessionOf(event)") == 1
    assert "const root = sessionOf(event);" in current
    assert "!managed(root)) continue;" in current
    assert "properties.sessionID" in _session_idle_branch(code)


#: What may be read of a job (docs/acceptance-paused-turns-opencode.md). Its `title` repeats the
#: command or the description, so it is as private as they are.
_JOB_FIELDS = {"id", "kind", "sessionID", "childSessionID", "status"}


def _job_reads(code: str) -> tuple[set[str], list[str]]:
    """The fields the v2 half reads of a job's `info`, and every other use of the word."""
    current = code.split("export default {")[1]
    fields = set(re.findall(r"\binfo\.(\w+)", current))
    # Handing `info` on whole, spreading it or indexing it would read a field no name shows.
    whole = [line.strip() for line in current.splitlines() if re.search(r"\binfo\b(?!\.\w)", line)]
    return fields, whole


def test_only_the_licensed_fields_of_a_job_are_read() -> None:
    fields, whole = _job_reads(_code(plugin_source(_COMMAND)))

    assert fields == _JOB_FIELDS
    assert whole == [
        "if (event.type === JOB) return data.info && data.info.sessionID;",
        "const followJob = (info, session, at) => {",
        "if (event.type === JOB) followJob(event.data.info, session, beganAt(event));",
    ]


def test_the_job_sweep_fires_on_a_read_it_must_catch() -> None:
    code = _code(plugin_source(_COMMAND))
    named = code.replace("info.status", "info.title", 1)
    spread = code.replace("info.status", "({ ...info }).status", 1)

    assert named != code and spread != code
    assert "title" in _job_reads(named)[0]
    assert _job_reads(spread)[1] != _job_reads(code)[1]


def test_the_session_id_check_fires_on_a_read_outside_session_idle() -> None:
    """Turned on a second read it must catch, so the case above means something."""
    code = _code(plugin_source(_COMMAND))
    poisoned = code.replace(
        "permission: permission", "permission: permission, asker: properties.sessionID", 1
    )

    assert poisoned != code, "the poison found nothing to replace, so it proves nothing"
    assert poisoned.split("export default {")[0].count("sessionID") > 1


def test_the_detector_fires_on_a_deliberately_poisoned_source() -> None:
    """Turned on a widening it must catch, so a passing sweep means something."""
    poisoned = _code(plugin_source(_COMMAND)).replace(
        "permission: permission", "permission: permission, metadata: properties.metadata"
    )

    assert any(field in poisoned for field in _UNLICENSED_FIELDS)


def test_the_session_identity_is_read_from_the_environment_and_never_embedded() -> None:
    """A session id baked into a file in the operator's config directory would outlive its
    session."""
    code = _code(plugin_source(_COMMAND))

    assert "process.env[SESSION_VARIABLE]" in code
    assert 'SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID"' in code


def test_the_v2_half_reads_no_identity_from_its_environment() -> None:
    """A shared server carries the environment of whichever pane started it."""
    current = _code(plugin_source(_COMMAND)).split("export default {")[1]

    assert "process.env" not in current
    assert "SESSION_VARIABLE" not in current


def test_the_generated_file_announces_itself_and_lands_where_it_is_named() -> None:
    """The marker is what removal checks before deleting; a drift here strands every install."""
    assert plugin_source(_COMMAND).startswith(PLUGIN_MARKER)
    assert PLUGIN_RELATIVE_PATH.suffix == ".mjs"
