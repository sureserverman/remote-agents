"""A `UserPromptSubmit` hands the hook the owner's prompt; no word of it may be kept.

The payload's `prompt` field is the owner's own words, and nothing this project renders uses
them (DEC-067's test: a field is admitted because something renders it). So the claim is about
the disk, not about a parser: after the hook has run, and after the service's drain has read
what the hook left, a sentinel planted in the prompt is found in **no file** under the activity
directory -- whatever the hook chose to write there.

It is also the rollback property (BL-108's plan, Task 1.1). A release that installs a
`UserPromptSubmit` group can be rolled back to one that does not know the event, and the group
stays installed. On that older code this event must still keep nothing and deliver nothing.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.activity_spool import (
    MAXIMUM_PAYLOAD_BYTES,
    SESSION_ID_VARIABLE,
    _observed_event,
    _write_privately,
    spool_agent_event,
)
from remote_agents.adapters.agents.claude.hooks import STEP_EVENTS
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.application.activity import drain_activity
from remote_agents.ports.provider_descriptor import HookLicence

_SENTINEL = "zq-sentinel-7c1e5b-never-persist"
_FIXTURES = Path(__file__).parents[1] / "provider_contract" / "fixtures"
_ANTIGRAVITY, _CLAUDE = _FIXTURES / "agy", _FIXTURES / "claude"

#: As Claude Code 2.1.282 sends it (hooks reference; measured 2026-09-24), with the sentinel as
#: the owner's prompt. Codex 0.155.1 sends the same event name and a `prompt` field.
_SUBMIT: dict[str, object] = {
    "session_id": "f4020001-e712-4832-9fc8-dd28d38d5b8a",
    "transcript_path": "/home/user/.claude/projects/infra/f4020001.jsonl",
    "cwd": "/tmp/scratch",
    "permission_mode": "auto",
    "hook_event_name": "UserPromptSubmit",
    "prompt": f"please count to ten {_SENTINEL}",
}


def _spool(tmp_path: Path) -> Path:
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    return directory


def _licence(provider: str) -> HookLicence:
    """The provider's real licence, never None: with None the spool keeps nothing for any
    payload, so every "kept nothing" assertion here would pass without testing anything."""
    licence = hook_licence(provider)
    assert licence is not None, f"{provider} has no hook licence"
    return licence


def _every_byte_under(directory: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file())


def _submit(directory: Path, provider: str) -> int:
    return spool_agent_event(
        io.BytesIO(json.dumps(_SUBMIT).encode("utf-8")),
        activity_directory=directory,
        environment={SESSION_ID_VARIABLE: "s-42"},
        now=lambda: datetime(2026, 9, 24, 21, 25, tzinfo=UTC),
        licence=lambda: _licence(provider),
    )


@pytest.mark.parametrize("provider", ["claude", "codex", "opencode"])
def test_a_submitted_prompt_is_kept_nowhere_and_delivers_nothing(
    provider: str, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    assert _submit(directory, provider) == 0
    assert _SENTINEL.encode() not in _every_byte_under(directory)
    # Not vacuous: since BL-108 a Claude or Codex submit does write -- the marker, holding only
    # the agent's own id for its session -- and that file is inside the sweep above. OpenCode
    # starts none (its "finished" would never end one).
    marker = directory / "turns" / "s-42"
    if provider == "opencode":
        assert not marker.exists()
    else:
        assert marker.read_bytes() == str(_SUBMIT["session_id"]).encode()

    assert drain_activity(directory) == ()
    assert _SENTINEL.encode() not in _every_byte_under(directory)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_submit_writes_the_marker_and_nothing_else(provider: str, tmp_path: Path) -> None:
    """The marker and the conversation mark are the whole of what a submit leaves: no record,
    and two files each holding only the agent's own id for its session -- the conversation mark
    since 2026-10-16, kept for the resume after a restart (DEC-067's terms)."""
    directory = _spool(tmp_path)

    _submit(directory, provider)

    written = sorted(path.relative_to(directory) for path in directory.rglob("*") if path.is_file())
    assert written == [Path("conversations") / "s-42", Path("turns") / "s-42"]
    for path in written:
        assert (directory / path).read_bytes() == str(_SUBMIT["session_id"]).encode("ascii")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_the_pre_marker_hook_keeps_nothing_of_a_submit_either(
    provider: str, tmp_path: Path
) -> None:
    """The rollback property, on the path a 0.48.1 hook runs for every event: read the payload,
    keep what `_observed_event` admits, write it. Since BL-108 a submit returns before that path,
    so it is run here directly -- it is still the code a rolled-back host executes."""
    directory = _spool(tmp_path)
    moment = datetime(2026, 9, 24, 21, 25, tzinfo=UTC)

    observed = _observed_event(
        io.BytesIO(json.dumps(_SUBMIT).encode("utf-8")), "s-42", moment, _licence(provider)
    )
    if observed is not None:
        _write_privately(observed, directory)

    assert _SENTINEL.encode() not in _every_byte_under(directory)
    assert drain_activity(directory) == ()
    assert _SENTINEL.encode() not in _every_byte_under(directory)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_prompt_past_the_bound_is_kept_nowhere(provider: str, tmp_path: Path) -> None:
    """Past the bound the hook still reads the event name from the prefix (DEC-104); the prompt
    it walks past on the way is decoded and dropped, never written."""
    directory = _spool(tmp_path)
    long_submit = {**_SUBMIT, "prompt": f"{_SENTINEL} " + "x" * (MAXIMUM_PAYLOAD_BYTES * 2)}

    spool_agent_event(
        io.BytesIO(json.dumps(long_submit).encode("utf-8")),
        activity_directory=directory,
        environment={SESSION_ID_VARIABLE: "s-42"},
        licence=lambda: _licence(provider),
    )

    assert (directory / "turns" / "s-42").read_bytes() == str(_SUBMIT["session_id"]).encode()
    assert _SENTINEL.encode() not in _every_byte_under(directory)


def test_the_sentinel_detector_can_fire(tmp_path: Path) -> None:
    """A sweep that could never find the sentinel would pass every test above vacuously."""
    directory = _spool(tmp_path)
    (directory / "planted.json").write_text(json.dumps(_SUBMIT), encoding="utf-8")

    assert _SENTINEL.encode() in _every_byte_under(directory)


def test_nothing_of_what_runs_in_the_background_is_kept_but_its_kind(tmp_path: Path) -> None:
    """Claude's `Stop` names each piece of work still running, its command among the names."""
    payload = json.loads((_CLAUDE / "stop_background.json").read_text("utf-8"))
    for entry in payload["background_tasks"]:
        for name in entry.keys() - {"type"}:
            entry[name] = f"{_SENTINEL} {name}"
    directory = _spool(tmp_path)

    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode("utf-8")),
        activity_directory=directory,
        environment={SESSION_ID_VARIABLE: "s-42"},
        now=lambda: datetime(2026, 12, 31, tzinfo=UTC),
        licence=lambda: _licence("claude"),
    )

    kept = _every_byte_under(directory)
    assert b'"shells"' in kept
    assert _SENTINEL.encode() not in kept
    assert _SENTINEL not in repr(drain_activity(directory))


@pytest.mark.parametrize("path", sorted(_ANTIGRAVITY.glob("*.json")), ids=lambda path: path.stem)
def test_antigravity_sends_the_prompt_with_every_event_and_none_of_it_is_kept(
    path: Path, tmp_path: Path
) -> None:
    """Its `lastUserInput` comes with each event, not with one that submits."""
    payload = json.loads(path.read_text("utf-8"))
    if "lastUserInput" not in payload:
        pytest.skip("not an event")
    directory = _spool(tmp_path)

    answer = spool_agent_event(
        io.BytesIO(json.dumps(payload | {"lastUserInput": _SENTINEL}).encode("utf-8")),
        activity_directory=directory,
        hook_name="agy",
        environment={SESSION_ID_VARIABLE: "s-42"},
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
        licence=lambda: _licence("agy"),
    )

    assert answer == 0
    assert _SENTINEL.encode() not in _every_byte_under(directory)
    assert _SENTINEL not in repr(drain_activity(directory))


@pytest.mark.parametrize("event", STEP_EVENTS)
def test_a_tool_event_given_to_the_spool_leaves_no_file(event: str, tmp_path: Path) -> None:
    """Claude's tool events go to a command of their own (`step_event`). One that reaches the spool
    all the same, by a hook written by hand, is no record and no news."""
    directory = _spool(tmp_path)
    payload = _SUBMIT | {
        "hook_event_name": event,
        "tool_name": "Bash",
        "tool_input": {"command": f"echo {_SENTINEL}", "description": _SENTINEL},
        "tool_response": {"stdout": _SENTINEL},
        "last_assistant_message": _SENTINEL,
        "error": _SENTINEL,
        "reason": "stop",
    }

    spooled = spool_agent_event(
        io.BytesIO(json.dumps(payload).encode()),
        activity_directory=directory,
        environment={SESSION_ID_VARIABLE: "s-42"},
        licence=lambda: _licence("claude"),
    )

    assert spooled == 0
    assert [path for path in directory.rglob("*") if path.is_file()] == []
    assert drain_activity(directory) == ()
