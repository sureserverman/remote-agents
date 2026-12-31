"""Unit tests for the agent hook's private activity spool."""

from __future__ import annotations

import io
import json
import os
import stat
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.agents.activity_spool import (
    _PLAIN_TOKEN,
    MAXIMUM_PAYLOAD_BYTES,
    SESSION_ID_VARIABLE,
    spool_agent_event,
)
from remote_agents.adapters.agents.codex import hooks as codex_hooks
from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.opencode.shared import binding_path
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import MAXIMUM_DETAIL_CHARACTERS

_STOP_PAYLOAD: dict[str, Any] = {
    "session_id": "f4020001-e712-4832-9fc8-dd28d38d5b8a",
    "transcript_path": "/home/user/.claude/projects/infra/f4020001.jsonl",
    "cwd": "/tmp/scratch",
    "prompt_id": "eed32c54-420b-475a-a542-35db69c102b6",
    "permission_mode": "auto",
    "effort": {"level": "high"},
    "hook_event_name": "Stop",
    "stop_hook_active": False,
    "last_assistant_message": "probe",
    "background_tasks": [],
    "session_crons": [],
}


def _clock(moment: datetime = datetime(2026, 8, 11, 14, 22, 33, 123456, tzinfo=UTC)):
    return lambda: moment


def _spool(tmp_path: Path) -> Path:
    directory = tmp_path / "activity"
    directory.mkdir(mode=0o700)
    return directory


def _stream(payload: object) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def _record(directory: Path) -> dict[str, Any]:
    entries = sorted(directory.iterdir())
    assert len(entries) == 1
    return json.loads(entries[0].read_text(encoding="utf-8"))


#: The one provider name these tests use on purpose to mean "no vertical declared it".
_UNDECLARED = "some-later-provider"


def _run(
    stream: io.BytesIO,
    directory: Path,
    session_id: str | None = "s-42",
    provider: str = "claude",
    **overrides,
) -> int:
    """Run the spool as the installed hook does: the provider's licence, looked up by hook name."""
    environment = {} if session_id is None else {SESSION_ID_VARIABLE: session_id}
    licence = hook_licence(provider)
    # A misspelt provider would get no licence, and every "writes nothing" test below would
    # then pass without testing anything; only the one deliberate stranger may have none.
    assert licence is not None or provider == _UNDECLARED, f"{provider} has no hook licence"
    arguments = {"now": _clock(), "licence": lambda: licence, "hook_name": provider}
    arguments.update(overrides)
    return spool_agent_event(
        stream, activity_directory=directory, environment=environment, **arguments
    )


def test_a_stop_payload_writes_exactly_one_private_file_named_by_session_and_time(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_STOP_PAYLOAD), directory) == 0

    entries = sorted(directory.iterdir())
    assert len(entries) == 1
    assert entries[0].name.startswith("s-42-")
    assert "20260811T142233123456Z" in entries[0].name
    assert stat.S_IMODE(entries[0].stat().st_mode) == 0o600


def test_a_stop_payload_keeps_only_the_fields_the_notification_needs(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    _run(_stream(_STOP_PAYLOAD), directory)

    assert _record(directory) == {
        "session_id": "s-42",
        "event": "Stop",
        "reason": None,
        "detail": "probe",
        "observed_at": "2026-08-11T14:22:33.123456+00:00",
        # `ask` joined the record on 2026-09-06 (DEC-074) — the class of thing an agent is
        # waiting on, kept apart from `detail` because a provider token is not the agent's
        # words. `None` here because a `Stop` is not waiting on anything, and because this
        # payload is Claude's, whose branch never populates it.
        "ask": None,
        # `paused` joined on 2026-10-17 (DEC-129): a boolean the licence decides, never a
        # payload field. `False` because nothing in this payload is still in flight.
        "paused": False,
        # `kind` and `confidence` joined on 2026-11-20 (BL-131): what the event means, from
        # the licence, so the drain never reads an event name.
        "kind": "completed",
        "confidence": "reported",
    }


def test_a_stop_payload_never_spools_the_filesystem_layout_it_carries(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    _run(_stream(_STOP_PAYLOAD), directory)

    spooled = sorted(directory.iterdir())[0].read_text(encoding="utf-8")
    assert "transcript_path" not in spooled
    assert "/tmp/scratch" not in spooled


@pytest.mark.parametrize(
    ("payload", "event", "reason", "detail"),
    [
        (
            {"hook_event_name": "StopFailure", "error": "rate_limit"},
            "StopFailure",
            "rate_limit",
            None,
        ),
        (
            {
                "hook_event_name": "Notification",
                "notification_type": "agent_needs_input",
                "message": "build needs your input",
            },
            "Notification",
            "agent_needs_input",
            "from the agents view: build needs your input",
        ),
    ],
)
def test_each_hook_event_spools_its_own_discriminating_field(
    tmp_path: Path, payload: dict[str, Any], event: str, reason: str, detail: str | None
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(payload), directory) == 0

    record = _record(directory)
    assert (record["event"], record["reason"], record["detail"]) == (event, reason, detail)


def test_a_detail_line_is_bounded_and_single_lined(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    message = "first line\n\tsecond   line " + "x" * MAXIMUM_DETAIL_CHARACTERS

    _run(_stream(_STOP_PAYLOAD | {"last_assistant_message": message}), directory)

    detail = _record(directory)["detail"]
    assert len(detail) == MAXIMUM_DETAIL_CHARACTERS
    assert detail.startswith("first line second line x")
    assert "\n" not in detail and "\t" not in detail


@pytest.mark.parametrize("session_id", [None, ""])
def test_without_the_session_variable_the_hook_writes_nothing_and_exits_zero(
    tmp_path: Path, session_id: str | None
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_STOP_PAYLOAD), directory, session_id=session_id) == 0

    assert list(directory.iterdir()) == []


@pytest.mark.parametrize(
    "session_id", ["../escape", "a/b", "..", "s\x0042", "s 42", "s\n42", "x" * 200]
)
def test_an_unsafe_session_variable_can_never_become_a_path(
    tmp_path: Path, session_id: str
) -> None:
    directory = _spool(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    assert _run(_stream(_STOP_PAYLOAD), directory, session_id=session_id) == 0

    assert list(directory.iterdir()) == []
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "raw",
    [b"", b"not json at all", b'{"hook_event_name": ', b"[1, 2, 3]", b'"Stop"', b"null"],
)
def test_a_malformed_payload_writes_nothing_and_exits_zero(tmp_path: Path, raw: bytes) -> None:
    directory = _spool(tmp_path)

    assert _run(io.BytesIO(raw), directory) == 0

    assert list(directory.iterdir()) == []


def test_a_payload_without_a_hook_event_name_writes_nothing(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    payload = dict(_STOP_PAYLOAD)
    del payload["hook_event_name"]

    assert _run(_stream(payload), directory) == 0

    assert list(directory.iterdir()) == []


def test_an_oversized_payload_is_neither_spooled_nor_read_unboundedly(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    oversized = _STOP_PAYLOAD | {"last_assistant_message": "x" * (MAXIMUM_PAYLOAD_BYTES * 4)}
    stream = _stream(oversized)

    assert _run(stream, directory) == 0

    assert list(directory.iterdir()) == []
    assert stream.tell() <= MAXIMUM_PAYLOAD_BYTES + 1


def test_an_unwritable_spool_exits_zero_without_raising(tmp_path: Path) -> None:
    blocked = tmp_path / "activity"
    blocked.write_text("a regular file stands where the spool should be", encoding="utf-8")

    assert _run(_stream(_STOP_PAYLOAD), blocked) == 0


@pytest.mark.skipif(os.getuid() == 0, reason="root ignores directory permissions")
def test_a_spool_that_cannot_be_created_exits_zero_without_raising(tmp_path: Path) -> None:
    # A spool the owner merely tightened is not this case: the owner can always widen its own
    # directory again, and the guard does, back to the 0700 the state directory declares. The
    # reachable failure is a spool that cannot be created at all, which is a parent that
    # refuses it.
    blocked = tmp_path / "blocked"
    blocked.mkdir(mode=0o500)
    try:
        assert _run(_stream(_STOP_PAYLOAD), blocked / "activity") == 0
        assert not (blocked / "activity").exists()
    finally:
        blocked.chmod(0o700)


@pytest.mark.skipif(os.getuid() == 0, reason="root ignores directory permissions")
def test_a_loosened_spool_is_returned_to_the_declared_mode_before_a_record_lands(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    directory.chmod(0o755)

    assert _run(_stream(_STOP_PAYLOAD), directory) == 0

    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert len(list(directory.iterdir())) == 1


def test_a_symlinked_spool_is_refused_rather_than_written_through(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    planted = tmp_path / "activity"
    planted.symlink_to(elsewhere, target_is_directory=True)

    assert _run(_stream(_STOP_PAYLOAD), planted) == 0

    assert list(elsewhere.iterdir()) == []


def test_two_events_in_the_same_tick_do_not_overwrite_each_other(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    _run(_stream(_STOP_PAYLOAD), directory)
    _run(_stream(_STOP_PAYLOAD | {"last_assistant_message": "second"}), directory)

    entries = sorted(directory.iterdir())
    assert len(entries) == 2
    assert {json.loads(entry.read_text(encoding="utf-8"))["detail"] for entry in entries} == {
        "probe",
        "second",
    }


def test_the_drain_is_never_stricter_than_the_spool_about_an_ask_token() -> None:
    """The two ends of the spool hold the same pattern, and nothing pinned them together.

    `activity_spool._PLAIN_TOKEN` bounds what a hook may WRITE; `application.activity._ASK_TOKEN`
    bounds what the drain will READ. They are deliberately two copies rather than one shared
    constant, and that argument is sound: a different process wrote the file, so the far end
    revalidates untrusted input rather than trusting the writer — the same reasoning
    `MAXIMUM_DETAIL_CHARACTERS` is written down for.

    **What the argument does not buy is silence when they diverge.** Widen the spool's pattern
    alone — to admit a longer tool name, say — and the drain quietly rejects what the spool now
    legitimately writes: a working ask degrades to `None`, no test fails anywhere, because each
    side's tests only ever exercise its own pattern. That is the shape of the `error_type` /
    `end_reason` incident this module's own comment records, and of the allow-list mutant that
    survived earlier in this same stage.

    The asserted direction is the one that matters: **everything the spool can write, the drain
    must accept.** The reverse is harmless — a drain that accepts more than any writer produces
    rejects nothing real.
    """
    from remote_agents.application.activity import _ASK_TOKEN

    writable = [
        "Bash",
        "a",
        "A" * 64,
        "Some_Tool-42",
        "-",
        "_",
        "0",
        "web-fetch_2",
    ]
    for token in writable:
        assert _PLAIN_TOKEN.fullmatch(token), f"fixture {token!r} is not spool-writable"
        assert _ASK_TOKEN.fullmatch(token), (
            f"the spool can write {token!r} and the drain refuses it — the two patterns have "
            "drifted, and a real ask would silently become None"
        )

    # And the bound itself, since a length change is the likeliest divergence.
    assert _PLAIN_TOKEN.fullmatch("A" * 64) and _ASK_TOKEN.fullmatch("A" * 64)
    assert not _PLAIN_TOKEN.fullmatch("A" * 65) and not _ASK_TOKEN.fullmatch("A" * 65)


# --- Codex `PermissionRequest` detail (DEC-098) ---------------------------------------------
#
# Every payload below is shaped from a real capture recorded in
# `docs/acceptance-2026-09-19-ask-payloads.md`, taken against codex-cli 0.154.0 in a disposable
# home. The key names are that measurement's, not a guess: `tool_input` is nested, `Bash` carries
# `command` + `description`, and `apply_patch` carries `command` alone.

_CODEX_PERMISSION_PAYLOAD: dict[str, Any] = {
    "session_id": "01a0b94c-92b7-7d13-a0ce-876ef3fa386d",
    "turn_id": "01a0b94c-e43c-7d50-8b98-1e1836eeccdd",
    "transcript_path": "/home/user/.codex/sessions/2026/09/19/rollout.jsonl",
    "cwd": "/home/user/workspace",
    "hook_event_name": "PermissionRequest",
    "model": "gpt-5.6-sol",
    "permission_mode": "default",
    "tool_name": "Bash",
    "tool_input": {
        "command": "whoami > /tmp/ra-drill-probe.txt",
        "description": "Do you want to allow the exact command to write /tmp/ra-drill-probe.txt?",
    },
}


def _codex_permission(tool_name: str = "Bash", **tool_input: Any) -> dict[str, Any]:
    payload = {**_CODEX_PERMISSION_PAYLOAD, "tool_name": tool_name}
    payload["tool_input"] = dict(tool_input)
    return payload


def test_a_codex_permission_request_says_what_it_is_asking(tmp_path: Path) -> None:
    """The reversal DEC-098 records: the agent's own reason, and the command it is about.

    Before this, 95 of 95 Codex `needs_answer` rows read `ask=Bash` and carried no detail at
    all -- "waiting for an answer about a shell command", which on a phone cannot tell an
    `rm -rf` from an `ls`.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _codex_permission(
                command="whoami > /tmp/ra-drill-probe.txt",
                description=(
                    "Do you want to allow the exact command to write /tmp/ra-drill-probe.txt?"
                ),
            )
        ),
        directory,
        provider="codex",
    )

    record = _record(directory)
    assert record["detail"] == (
        "Do you want to allow the exact command to write /tmp/ra-drill-probe.txt? "
        "— $ whoami > /tmp/ra-drill-probe.txt"
    )
    assert record["ask"] == "Bash", "the class stays the headline; the words are beside it"


def test_a_codex_apply_patch_permission_request_carries_its_command_alone(
    tmp_path: Path,
) -> None:
    """`apply_patch` was measured carrying `command` and **no** `description`.

    So the rendered shape has to survive a missing half rather than assume both. This is the
    case that would have produced `"None — $ ..."` had the formatter been written from the
    `Bash` sample alone.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _codex_permission(
                "apply_patch",
                command=(
                    "*** Begin Patch\n*** Update File: README.md\n@@\n drill\n+EDIT\n*** End Patch"
                ),
            )
        ),
        directory,
        provider="codex",
    )

    record = _record(directory)
    assert record["detail"] is not None
    assert record["detail"].startswith("$ *** Begin Patch")
    assert "—" not in record["detail"], "no dangling separator for the half that is absent"
    assert record["ask"] == "apply_patch"


def test_a_codex_permission_request_with_only_a_reason_renders_that_half_alone(
    tmp_path: Path,
) -> None:
    """The mirror of the case above, so the formatter is pinned from both sides."""
    directory = _spool(tmp_path)

    _run(
        _stream(_codex_permission(description="Allow writing in the working directory?")),
        directory,
        provider="codex",
    )

    record = _record(directory)
    assert record["detail"] == "Allow writing in the working directory?"
    assert "$" not in record["detail"], "no empty command marker for the half that is absent"


def test_a_codex_permission_request_carrying_neither_key_is_still_a_record(
    tmp_path: Path,
) -> None:
    """Wordless, never dropped.

    A silent ask is the exact failure DEC-098 reverses, so a payload this parser cannot find
    words in must still arrive as a `needs_answer` the owner can act on -- with its class, and
    with `detail` absent rather than invented.
    """
    directory = _spool(tmp_path)

    _run(_stream(_codex_permission("Read")), directory, provider="codex")

    record = _record(directory)
    assert record["detail"] is None, "nothing invents words the payload did not carry"
    assert record["ask"] == "Read"
    assert record["event"] == "PermissionRequest"


def test_a_codex_permission_request_detail_is_bounded_to_one_line(tmp_path: Path) -> None:
    """`apply_patch`'s command is a multi-line patch envelope, not a one-line shell string.

    It is the first detail source this project has read that is *structurally* multi-line, so
    the bound is asserted on the shape that actually arrives rather than on a synthetic essay.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _codex_permission(
                "apply_patch",
                command="*** Begin Patch\n" + ("a" * 400) + "\n*** End Patch",
            )
        ),
        directory,
        provider="codex",
    )

    detail = _record(directory)["detail"]
    assert "\n" not in detail
    assert len(detail) <= MAXIMUM_DETAIL_CHARACTERS


def test_a_codex_permission_request_never_spools_the_layout_its_payload_carries(
    tmp_path: Path,
) -> None:
    """DEC-098 widened the licence by exactly two keys and no further.

    `transcript_path` and `cwd` are on this event and remain refused; the amendment note on the
    2026-08-29 acceptance document says so in the same words.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(_codex_permission(command="ls", description="List files")),
        directory,
        provider="codex",
    )

    written = json.dumps(_record(directory))
    assert "/home/user/.codex" not in written
    assert "/home/user/workspace" not in written


# --- Codex `auto_review` (2026-10-01) ----------------------------------------------------------
#
# Record shapes measured on codex-cli 0.159.3: `turn_context` carries the reviewer at
# `payload.approvals_reviewer`; a `/permissions` change writes `thread_settings_applied` with it
# at `payload.thread_settings.approvals_reviewer`.


def _turn_context(reviewer: str) -> dict[str, Any]:
    return {
        "timestamp": "2026-10-01T06:08:45.486Z",
        "type": "turn_context",
        "payload": {"approval_policy": "on-request", "approvals_reviewer": reviewer},
    }


def _settings_applied(reviewer: str) -> dict[str, Any]:
    return {
        "timestamp": "2026-10-01T06:08:45.486Z",
        "type": "event_msg",
        "payload": {
            "type": "thread_settings_applied",
            "thread_settings": {"approval_policy": "on-request", "approvals_reviewer": reviewer},
        },
    }


def _rollout(
    tmp_path: Path, *records: dict[str, Any], filler: int = 0, trailing_newline: bool = True
) -> Path:
    path = tmp_path / "rollout.jsonl"
    lines = [json.dumps(record) for record in records]
    noise = json.dumps({"type": "response_item", "payload": {"text": "x" * 200}})
    text = "\n".join(lines + [noise] * filler) + ("\n" if trailing_newline else "")
    path.write_text(text, encoding="utf-8")
    return path


def _codex_permission_in(rollout: Path) -> dict[str, Any]:
    return {**_codex_permission(command="ls"), "transcript_path": str(rollout)}


def test_a_codex_permission_request_answered_by_its_auto_reviewer_is_not_spooled(
    tmp_path: Path,
) -> None:
    """The owner sees no prompt under `auto_review`, so there is nothing to answer.

    One such session sent about 340 `needs_answer` notifications in two days.
    """
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("user"), _turn_context("auto_review"))

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert list(directory.iterdir()) == []


def test_a_codex_permission_request_is_spooled_once_the_owner_reviews_again(
    tmp_path: Path,
) -> None:
    """The newest setting wins, and a mid-session change is its own record shape."""
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"), _settings_applied("user"))

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert _record(directory)["event"] == "PermissionRequest"


def test_a_codex_permission_request_finds_a_setting_far_from_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long turn writes no setting, so the newest one can sit many chunks back.

    The chunk is shrunk so the setting is several chunks away and lines straddle chunk edges.
    """
    monkeypatch.setattr(codex_hooks, "_ROLLOUT_CHUNK_BYTES", 97)
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"), filler=50)

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert list(directory.iterdir()) == []


def test_a_codex_permission_request_with_an_unreadable_rollout_is_still_spooled(
    tmp_path: Path,
) -> None:
    """Not knowing who reviews costs a notification, never a silent ask."""
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, filler=3)

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")
    _run(_stream(_codex_permission_in(tmp_path / "missing.jsonl")), directory, provider="codex")

    assert len(list(directory.iterdir())) == 2


def test_the_older_name_for_the_auto_reviewer_is_silenced_too(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("guardian_subagent"))

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("reviewer", ["", "someone_new"])
def test_a_reviewer_this_project_does_not_know_is_heard(reviewer: str, tmp_path: Path) -> None:
    """An allowlist, not "anything but `user`": a new value may still prompt the owner."""
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"), _turn_context(reviewer))

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert _record(directory)["event"] == "PermissionRequest"


def test_a_reviewer_quoted_in_other_records_does_not_silence_an_ask(tmp_path: Path) -> None:
    """Only `turn_context` and `thread_settings_applied` say who reviews.

    Agent text quoting the setting, and a record of another type carrying the key, are newer
    than the real setting here and must both be passed over.
    """
    directory = _spool(tmp_path)
    rollout = _rollout(
        tmp_path,
        _turn_context("user"),
        {"type": "session_meta", "payload": {"approvals_reviewer": "auto_review"}},
        {
            "type": "event_msg",
            "payload": {"type": "other", "thread_settings": {"approvals_reviewer": "auto_review"}},
        },
        {"type": "response_item", "payload": {"text": '"approvals_reviewer": "auto_review"'}},
    )

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert _record(directory)["event"] == "PermissionRequest"


def test_a_rollout_without_a_trailing_newline_is_read_to_its_last_line(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    rollout = _rollout(
        tmp_path, _turn_context("user"), _turn_context("auto_review"), trailing_newline=False
    )

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert list(directory.iterdir()) == []


def test_a_setting_longer_than_a_chunk_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(codex_hooks, "_ROLLOUT_CHUNK_BYTES", 97)
    directory = _spool(tmp_path)
    context = _turn_context("auto_review")
    context["payload"]["base_instructions"] = "y" * 1000
    rollout = _rollout(tmp_path, context, filler=2)

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert list(directory.iterdir()) == []


def test_a_setting_past_the_scan_limit_is_heard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rollout that names no reviewer near its end costs one bounded read, then notifies."""
    monkeypatch.setattr(codex_hooks, "_ROLLOUT_CHUNK_BYTES", 97)
    monkeypatch.setattr(codex_hooks, "_ROLLOUT_SCAN_BYTES", 1000)
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"), filler=50)

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert _record(directory)["event"] == "PermissionRequest"


def test_a_failure_reading_the_reviewer_is_heard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The spool swallows every exception and writes nothing, which here is the silent ask."""

    def explode(path: Path) -> str:
        raise RecursionError

    monkeypatch.setattr(codex_hooks, "_newest_reviewer", explode)
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"))

    _run(_stream(_codex_permission_in(rollout)), directory, provider="codex")

    assert _record(directory)["event"] == "PermissionRequest"


def test_a_codex_stop_is_spooled_under_auto_review(tmp_path: Path) -> None:
    """Only the ask is the reviewer's to answer; a finished turn is still news."""
    directory = _spool(tmp_path)
    rollout = _rollout(tmp_path, _turn_context("auto_review"))
    payload = {
        **_CODEX_PERMISSION_PAYLOAD,
        "hook_event_name": "Stop",
        "transcript_path": str(rollout),
        "last_assistant_message": "done",
    }

    _run(_stream(payload), directory, provider="codex")

    (path,) = _records(directory)
    assert _read(path)["event"] == "Stop"


# --- Claude `PermissionRequest` (DEC-098, DEC-051) --------------------------------------------
#
# Shaped from real captures in `docs/acceptance-2026-09-19-ask-payloads.md`, taken against
# Claude Code v2.1.278. `Bash` carries the same two keys Codex's does -- which is why one reader
# serves both -- while `Edit` carries a path and `AskUserQuestion` carries a list.

_CLAUDE_PERMISSION_PAYLOAD: dict[str, Any] = {
    "session_id": "6b1c1f10-6d2f-4a3f-9a4e-0c2b8f4f1a22",
    "transcript_path": "/home/user/.claude/projects/infra/6b1c1f10.jsonl",
    "cwd": "/home/user/workspace",
    "prompt_id": "40cd6023-f3c1-4390-ae1b-316780d135a5",
    "permission_mode": "default",
    "hook_event_name": "PermissionRequest",
    "tool_name": "Bash",
    "tool_input": {},
}


def _claude_permission(tool_name: str = "Bash", **tool_input: Any) -> dict[str, Any]:
    payload = {**_CLAUDE_PERMISSION_PAYLOAD, "tool_name": tool_name}
    payload["tool_input"] = dict(tool_input)
    return payload


def test_a_claude_bash_permission_request_says_what_it_is_asking(tmp_path: Path) -> None:
    """The same two keys Codex's `Bash` carries, read by the same reader.

    Claude's `needs_answer` was no better off than Codex's before this: the only detail it ever
    carried was the constant `Claude needs your permission`, 86 times since 2026-09-01.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _claude_permission(
                command='curl -s -o /dev/null -w "%{http_code}" https://example.com',
                description="Check HTTP status code for example.com",
            )
        ),
        directory,
    )

    record = _record(directory)
    assert record["detail"] == (
        "Check HTTP status code for example.com "
        '— $ curl -s -o /dev/null -w "%{http_code}" https://example.com'
    )
    assert record["ask"] == "Bash"


def test_a_claude_file_permission_request_names_the_file(tmp_path: Path) -> None:
    """`Edit` carries no command and no description -- it carries the path it wants to change.

    Its `old_string` and `new_string` carry file CONTENT and are deliberately not read: the
    owner is being asked which file, not shown a diff on their phone.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _claude_permission(
                "Edit",
                file_path="/home/user/workspace/README.md",
                old_string="a secret sentence from the file",
                new_string="another secret sentence",
                replace_all=False,
            )
        ),
        directory,
    )

    record = _record(directory)
    assert record["detail"] == "/home/user/workspace/README.md"
    assert record["ask"] == "Edit"
    written = json.dumps(record)
    assert "secret sentence" not in written, "file content is not what the ask is about"


def test_a_claude_question_permission_request_carries_the_question(tmp_path: Path) -> None:
    """`AskUserQuestion` nests its text one level deeper, inside a list.

    The question is the single most answerable thing this service can put on a phone, so the
    reader descends to it -- but only to the first question's text, never the options.
    """
    directory = _spool(tmp_path)

    _run(
        _stream(
            _claude_permission(
                "AskUserQuestion",
                questions=[
                    {
                        "question": "Do you prefer tabs or spaces for indentation?",
                        "header": "Indentation",
                        "options": [{"label": "Spaces", "description": "…"}],
                        "multiSelect": False,
                    }
                ],
            )
        ),
        directory,
    )

    record = _record(directory)
    assert record["detail"] == "Do you prefer tabs or spaces for indentation?"
    assert record["ask"] == "AskUserQuestion"


def test_a_claude_permission_request_never_spools_the_layout_it_carries(tmp_path: Path) -> None:
    """DEC-098 admits the ask's words and nothing around them, on this provider too."""
    directory = _spool(tmp_path)

    _run(_stream(_claude_permission(command="ls", description="List files")), directory)

    written = json.dumps(_record(directory))
    assert "/home/user/.claude/projects" not in written
    assert "/home/user/workspace" not in written


def test_a_claude_permission_request_with_an_unreadable_tool_input_is_still_a_record(
    tmp_path: Path,
) -> None:
    """Wordless, never dropped -- the rule is the provider-independent one."""
    directory = _spool(tmp_path)

    payload = {**_CLAUDE_PERMISSION_PAYLOAD, "tool_name": "Read", "tool_input": "not a mapping"}
    _run(_stream(payload), directory)

    record = _record(directory)
    assert record["detail"] is None
    assert record["ask"] == "Read"
    assert record["event"] == "PermissionRequest"


# --- The "a turn started" marker (BL-108, DEC-104) ---------------------------------------------

_SUBMIT_PAYLOAD: dict[str, Any] = {
    "session_id": "f4020001-e712-4832-9fc8-dd28d38d5b8a",
    "transcript_path": "/home/user/.claude/projects/infra/f4020001.jsonl",
    "cwd": "/tmp/scratch",
    "permission_mode": "auto",
    "hook_event_name": "UserPromptSubmit",
    "prompt": "count to ten",
}


def _marker(directory: Path, session_id: str = "s-42") -> Path:
    return directory / "turns" / session_id


def _records(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.json"))


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_submit_starts_a_marker_and_spools_no_record(provider: str, tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_SUBMIT_PAYLOAD), directory, provider=provider) == 0

    assert _marker(directory).is_file()
    assert _marker(directory).read_bytes() == _SUBMIT_PAYLOAD["session_id"].encode()
    assert _records(directory) == []


@pytest.mark.parametrize(
    ("provider", "event"), [("claude", "Stop"), ("claude", "StopFailure"), ("codex", "Stop")]
)
def test_a_finished_turn_ends_the_marker_and_still_spools(
    provider: str, event: str, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory, provider=provider)

    finished = {**_STOP_PAYLOAD, "hook_event_name": event, "error": "rate_limit"}
    assert _run(_stream(finished), directory, provider=provider) == 0

    assert not _marker(directory).exists()
    assert len(_records(directory)) == 1


def test_a_claude_turn_paused_on_background_work_ends_the_marker_and_spools_it_paused(
    tmp_path: Path,
) -> None:
    """DEC-129 keeps DEC-104: the paused `Stop` ends its turn, and the wake-up starts the next."""
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory)

    shell = {"id": "b", "type": "shell", "status": "running", "command": "sleep 40"}
    paused = {**_STOP_PAYLOAD, "background_tasks": [shell]}
    assert _run(_stream(paused), directory) == 0

    assert not _marker(directory).exists()
    (record,) = _records(directory)
    document = json.loads(record.read_text(encoding="utf-8"))
    assert document["paused"] is True, document
    assert "sleep" not in record.read_text(encoding="utf-8")


def test_an_event_that_neither_starts_nor_ends_a_turn_leaves_the_marker(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory)

    notification = {**_STOP_PAYLOAD, "hook_event_name": "Notification"}
    _run(_stream(notification), directory)

    assert _marker(directory).is_file()


@pytest.mark.parametrize("session_id", [None, "../escape", "a b"])
def test_an_unmanaged_or_malformed_session_starts_no_marker(
    session_id: str | None, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_SUBMIT_PAYLOAD), directory, session_id=session_id) == 0

    assert not (directory / "turns").exists()
    assert list(tmp_path.rglob("escape")) == []


def test_a_payload_that_is_not_json_starts_no_marker(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(io.BytesIO(b"UserPromptSubmit"), directory) == 0

    assert not (directory / "turns").exists()


class _Exploding:
    def start(self, session_id: str, owner: str | None = None) -> None:
        raise RuntimeError("disk on fire")

    def end(self, session_id: str) -> None:
        raise RuntimeError("disk on fire")

    def end_if_owned_by(self, session_id: str, owner: object) -> None:
        raise RuntimeError("disk on fire")


@pytest.mark.parametrize("payload", [_SUBMIT_PAYLOAD, _STOP_PAYLOAD])
def test_a_marker_that_cannot_be_written_never_fails_the_hook(
    payload: dict[str, Any], tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(payload), directory, markers=_Exploding()) == 0


def test_opencode_never_starts_a_marker(tmp_path: Path) -> None:
    """Its "finished" is `session.idle`, which ends no marker, so one started there would stick."""
    directory = _spool(tmp_path)

    assert _run(_stream(_SUBMIT_PAYLOAD), directory, provider="opencode") == 0

    assert not (directory / "turns").exists()


def test_a_marker_that_cannot_be_ended_still_leaves_the_finished_record(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_STOP_PAYLOAD), directory, markers=_Exploding()) == 0

    assert len(_records(directory)) == 1


_LONG = "x" * (MAXIMUM_PAYLOAD_BYTES * 4)
_SENTINEL = "turn-marker-sentinel-5b1d"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_an_over_bound_submit_still_starts_its_marker_and_is_read_only_to_the_bound(
    provider: str, tmp_path: Path
) -> None:
    """A pasted prompt past the bound is the owner's turn all the same (DEC-104).

    Its record was never kept, and still is not; only its event name is recovered, from the
    bounded prefix, so the relay does not read that streaming turn as idle.
    """
    directory = _spool(tmp_path)
    stream = _stream({**_SUBMIT_PAYLOAD, "prompt": f"{_SENTINEL} {_LONG}"})

    assert _run(stream, directory, provider=provider) == 0

    assert _marker(directory).is_file()
    assert _records(directory) == []
    assert stream.tell() <= MAXIMUM_PAYLOAD_BYTES + 1
    assert not any(
        _SENTINEL.encode() in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    )


def test_an_over_bound_stop_still_ends_its_marker_and_spools_nothing(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory)

    assert _run(_stream({**_STOP_PAYLOAD, "last_assistant_message": _LONG}), directory) == 0

    assert not _marker(directory).exists()
    assert _records(directory) == []


def test_an_event_name_past_the_bound_is_not_guessed(tmp_path: Path) -> None:
    """When the event name comes after the long field, it is not in the prefix: no marker."""
    directory = _spool(tmp_path)
    late = {"session_id": "s", "prompt": _LONG, "hook_event_name": "UserPromptSubmit"}

    assert _run(_stream(late), directory) == 0

    assert not (directory / "turns").exists()


def test_an_event_name_quoted_inside_a_value_is_never_read_as_the_event(tmp_path: Path) -> None:
    """Only a top-level key counts: a prompt that spells the key and a value names no event."""
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory)
    spoof = {
        "session_id": "s",
        "prompt": '{"hook_event_name": "Stop"} "hook_event_name": "Stop" ' + _LONG,
        "hook_event_name": "UserPromptSubmit",
    }

    assert _run(_stream(spoof), directory) == 0

    assert _marker(directory).is_file()


@pytest.mark.parametrize("provider", ["opencode", _UNDECLARED])
def test_only_claude_and_codex_start_a_marker(provider: str, tmp_path: Path) -> None:
    """DEC-104 scopes markers to the two agents whose `Stop` ends them; a provider added later
    starts none until someone decides it should."""
    directory = _spool(tmp_path)

    assert _run(_stream(_SUBMIT_PAYLOAD), directory, provider=provider) == 0

    assert not (directory / "turns").exists()
    assert list(directory.iterdir()) == []


def test_a_licence_that_cannot_load_costs_its_turns_end_and_never_the_agent(
    tmp_path: Path,
) -> None:
    """Since BL-131 the licence says which event ends a turn, so a vertical that fails to load
    leaves its started marker for the screen read to close (DEC-104), and the hook still
    answers success. The accepted cost of the design (Sub-plan 4, design point 3); until then
    ending a marker needed no licence."""
    directory = _spool(tmp_path)
    _run(_stream(_SUBMIT_PAYLOAD), directory)
    assert _marker(directory).is_file()

    def broken() -> None:
        raise ImportError("half installed")

    assert _run(_stream(_STOP_PAYLOAD), directory, licence=broken) == 0

    assert _marker(directory).is_file()
    assert _records(directory) == []


@pytest.mark.parametrize(
    "payload",
    [
        _STOP_PAYLOAD,
        {"hook_event_name": "StopFailure", "error": "rate_limit"},
        {"hook_event_name": "SomeFutureEvent", "message": "words"},
    ],
)
def test_an_undeclared_provider_writes_nothing(payload: dict[str, Any], tmp_path: Path) -> None:
    """A hook with no licence is admitted nothing (BL-050, master call 10).

    Before the licences, an unknown provider fell into Claude's branch, which admits any plain
    event name and reads Claude's fields -- so a provider nobody had measured would have spooled
    whatever Claude's allow-list happened to match in its payloads.
    """
    directory = _spool(tmp_path)

    assert _run(_stream(payload), directory, provider=_UNDECLARED) == 0
    assert _run(_stream(payload), directory, licence=lambda: None) == 0

    assert list(directory.iterdir()) == []


def _as(agent: str, payload: dict[str, Any]) -> io.BytesIO:
    return _stream({**payload, "session_id": agent})


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_nested_agents_stop_leaves_its_parents_marker(provider: str, tmp_path: Path) -> None:
    """A `claude -p` or `codex exec` run by a tool call inherits the pane's session id, so its
    hooks fire against the parent's marker. Its `Stop` must not end the parent's running turn."""
    directory = _spool(tmp_path)
    _run(_as("parent", _SUBMIT_PAYLOAD), directory, provider=provider)

    _run(_as("child", _SUBMIT_PAYLOAD), directory, provider=provider)
    _run(_as("child", _STOP_PAYLOAD), directory, provider=provider)
    assert _marker(directory).is_file()

    _run(_as("parent", _STOP_PAYLOAD), directory, provider=provider)
    assert not _marker(directory).exists()


def test_an_over_bound_stop_from_the_owner_still_ends_its_marker(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _run(_as("parent", _SUBMIT_PAYLOAD), directory)

    _run(_as("child", {**_STOP_PAYLOAD, "last_assistant_message": _LONG}), directory)
    assert _marker(directory).is_file()
    _run(_as("parent", {**_STOP_PAYLOAD, "last_assistant_message": _LONG}), directory)

    assert not _marker(directory).exists()


def test_a_stop_whose_payload_names_no_agent_leaves_an_owned_marker(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _run(_as("parent", _SUBMIT_PAYLOAD), directory)
    anonymous = {key: value for key, value in _STOP_PAYLOAD.items() if key != "session_id"}

    _run(_stream(anonymous), directory)

    assert _marker(directory).is_file()


# -- A hook whose provider has a roster is named by its payload, not its environment (DEC-126) --

#: The 2026-10-13 incident's thread: minted 16:14:01.574 UTC by the engineering-skills pane, but
#: run by a daemon the obsidian-wiki pane had started, whose session variable it inherited.
_INCIDENT_THREAD = "01a1360a-d366-7913-abdc-27aa12faf338"
_ASKING = "8b4f34c9-92c9-45db-bb45-1ab0c24dd7bb"
_DAEMON_STARTER = "840f2da2-543c-4299-b676-fe8d10895be3"


def _codex_payload(workspace: Path, event: str = "Stop") -> dict[str, Any]:
    return {
        **_STOP_PAYLOAD,
        "session_id": _INCIDENT_THREAD,
        "cwd": str(workspace),
        "hook_event_name": event,
        "last_assistant_message": "Allow the read-only planning-plugin probe?",
    }


def _roster(directory: Path, *entries: RosterEntry) -> None:
    write_roster(roster_path(directory, "codex"), entries)


def _asking_pane(workspace: Path) -> RosterEntry:
    return RosterEntry(
        _ASKING, str(workspace.resolve()), datetime(2026, 10, 13, 16, 14, 0, 387761, tzinfo=UTC)
    )


def test_a_rostered_hook_names_the_pane_that_asked_not_the_daemons_starter(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))

    assert (
        _run(_stream(_codex_payload(workspace)), directory, _DAEMON_STARTER, provider="codex") == 0
    )

    assert [record["session_id"] for record in map(_read, _records(directory))] == [_ASKING]


def test_a_rostered_hook_that_resolves_to_nobody_writes_nothing_whatever_its_environment(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(elsewhere))

    for event in ("UserPromptSubmit", "Stop", "PermissionRequest"):
        payload = _codex_payload(workspace, event)
        assert _run(_stream(payload), directory, _DAEMON_STARTER, provider="codex") == 0

    assert _records(directory) == []
    assert not (directory / "turns").exists()


def test_an_empty_roster_names_nobody_even_with_an_environment_id(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _roster(directory)

    assert (
        _run(_stream(_codex_payload(tmp_path)), directory, _DAEMON_STARTER, provider="codex") == 0
    )

    assert _records(directory) == []


def test_a_rostered_hook_needs_no_environment_id(tmp_path: Path) -> None:
    """A daemon started outside any managed pane carries no variable, and must still be heard."""
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))

    assert _run(_stream(_codex_payload(workspace)), directory, None, provider="codex") == 0

    assert [record["session_id"] for record in map(_read, _records(directory))] == [_ASKING]


def test_a_rostered_submit_starts_the_resolved_sessions_marker(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    submit = {**_SUBMIT_PAYLOAD, "session_id": _INCIDENT_THREAD, "cwd": str(workspace)}

    _run(_stream(submit), directory, _DAEMON_STARTER, provider="codex")

    assert _marker(directory, _ASKING).read_bytes() == _INCIDENT_THREAD.encode()
    assert not _marker(directory, _DAEMON_STARTER).exists()


def test_an_oversized_rostered_submit_still_finds_its_session_from_the_prefix(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    submit = {
        "session_id": _INCIDENT_THREAD,
        "cwd": str(workspace),
        "hook_event_name": "UserPromptSubmit",
        "prompt": "x" * (MAXIMUM_PAYLOAD_BYTES * 2),
    }

    _run(_stream(submit), directory, _DAEMON_STARTER, provider="codex")

    assert _marker(directory, _ASKING).is_file()


def test_another_providers_roster_does_not_change_this_hooks_identity(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _roster(directory)  # Codex's, and empty

    assert _run(_stream(_STOP_PAYLOAD), directory, "s-42", provider="claude") == 0

    assert [record["session_id"] for record in map(_read, _records(directory))] == ["s-42"]


def test_a_rostered_record_never_carries_the_payloads_folder(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "a-folder-name-nobody-else-uses"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))

    _run(_stream(_codex_payload(workspace)), directory, None, provider="codex")

    (record,) = _records(directory)
    assert workspace.name.encode() not in record.read_bytes()


def test_a_roster_others_can_read_redirects_nothing_and_falls_back_to_nothing(
    tmp_path: Path,
) -> None:
    """A roster that is not the service's names nobody; it never hands control back to the env."""
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    roster_path(directory, "codex").chmod(0o644)

    assert (
        _run(_stream(_codex_payload(workspace)), directory, _DAEMON_STARTER, provider="codex") == 0
    )

    assert _records(directory) == []


def test_an_unresolved_stop_ends_no_marker_and_a_resolved_one_ends_only_its_own(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    submit = {**_SUBMIT_PAYLOAD, "session_id": _INCIDENT_THREAD, "cwd": str(workspace)}
    _run(_stream(submit), directory, _DAEMON_STARTER, provider="codex")
    # The daemon starter's own turn, marked by a pane-local hook before it ended.
    _run(_stream(_SUBMIT_PAYLOAD), directory, _DAEMON_STARTER, provider="claude")

    stray = _codex_payload(tmp_path / "nowhere")
    _run(_stream(stray), directory, _DAEMON_STARTER, provider="codex")
    assert _marker(directory, _ASKING).is_file()
    assert _marker(directory, _DAEMON_STARTER).is_file()

    _run(_stream(_codex_payload(workspace)), directory, _DAEMON_STARTER, provider="codex")
    assert not _marker(directory, _ASKING).exists()
    assert _marker(directory, _DAEMON_STARTER).is_file()


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# -- A thread-filed record says whether its thread is the session's own (BL-169) ---------------


def _bound(directory: Path, session_id: str, thread: str) -> None:
    from remote_agents.adapters.agents.thread_binding import consume_nonce, mint_nonce

    assert consume_nonce(directory, session_id, mint_nonce(directory, session_id), thread) is None


def test_a_codex_record_of_a_bound_thread_is_marked_exact_and_keeps_no_thread_or_folder(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    _bound(directory, _ASKING, _INCIDENT_THREAD)

    assert _run(_stream(_codex_payload(workspace)), directory, None, provider="codex") == 0

    (path,) = _records(directory)
    record = _read(path)
    assert record["session_id"] == _ASKING
    assert record["exact"] is True
    spooled = path.read_text(encoding="utf-8")
    assert _INCIDENT_THREAD not in spooled
    assert workspace.name not in spooled


def test_a_codex_record_of_the_sessions_resumed_thread_is_marked_exact(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(
        directory,
        RosterEntry(
            _ASKING,
            str(workspace.resolve()),
            datetime(2026, 10, 13, 16, 14, 0, 387761, tzinfo=UTC),
            resume_source_id=_INCIDENT_THREAD,
        ),
    )

    assert _run(_stream(_codex_payload(workspace)), directory, None, provider="codex") == 0

    assert _read(_records(directory)[0])["exact"] is True


def test_a_codex_record_filed_by_the_folder_fallback_is_not_exact(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))

    assert _run(_stream(_codex_payload(workspace)), directory, None, provider="codex") == 0

    assert _read(_records(directory)[0])["exact"] is False


def test_a_codex_record_with_an_untrusted_binding_store_is_kept_and_not_exact(
    tmp_path: Path,
) -> None:
    directory = _spool(tmp_path)
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    _roster(directory, _asking_pane(workspace))
    _bound(directory, _ASKING, _INCIDENT_THREAD)
    (directory / "thread-binding" / "threads").chmod(0o755)

    assert _run(_stream(_codex_payload(workspace)), directory, None, provider="codex") == 0

    assert _read(_records(directory)[0])["exact"] is False


def test_a_record_of_an_agent_not_filed_by_thread_carries_no_exact_field(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_STOP_PAYLOAD), directory) == 0

    assert "exact" not in _read(_records(directory)[0])


# --- The started mark (DEC-135) -------------------------------------------------------------

_SESSION_START_PAYLOAD: dict[str, Any] = {
    "session_id": "f4020001-e712-4832-9fc8-dd28d38d5b8a",
    "transcript_path": "/home/user/.claude/projects/infra/f4020001.jsonl",
    "cwd": "/tmp/scratch",
    "model": "claude-opus-5-5",
    "source": "startup",
    "hook_event_name": "SessionStart",
}


def _started(directory: Path, session_id: str = "s-42") -> Path:
    return directory / "started" / session_id


def test_a_managed_session_start_leaves_an_empty_mark_and_no_record(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_SESSION_START_PAYLOAD), directory) == 0

    assert _started(directory).is_file()
    assert _started(directory).read_bytes() == b""
    assert stat.S_IMODE(_started(directory).stat().st_mode) == 0o600
    assert _records(directory) == []


def test_a_session_this_service_did_not_start_leaves_no_mark(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_SESSION_START_PAYLOAD), directory, session_id=None) == 0

    assert not (directory / "started").exists()
    assert _records(directory) == []


def test_a_link_planted_at_the_mark_is_refused_rather_than_written_through(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    (directory / "started").mkdir(mode=0o700)
    target = tmp_path / "elsewhere"
    target.write_bytes(b"untouched")
    _started(directory).symlink_to(target)

    assert _run(_stream(_SESSION_START_PAYLOAD), directory) == 0

    assert target.read_bytes() == b"untouched"
    assert _records(directory) == []


def test_a_mark_that_cannot_be_written_costs_the_agent_nothing(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    (directory / "started").write_bytes(b"a file where the directory belongs")

    assert _run(_stream(_SESSION_START_PAYLOAD), directory) == 0

    assert _records(directory) == []


@pytest.mark.parametrize("provider", ["codex", _UNDECLARED])
def test_only_a_provider_that_declares_the_event_gets_a_mark(provider: str, tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_SESSION_START_PAYLOAD), directory, provider=provider) == 0

    assert not (directory / "started").exists()


_IDLE_PAYLOAD: dict[str, Any] = {"hook_event_name": "session.idle", "session_id": "ses_01ABC"}


def test_an_opencode_idle_marks_its_conversation_and_keeps_the_id_out_of_the_record(
    tmp_path: Path,
) -> None:
    """OpenCode's own id is the resume's handle and nothing else (BL-134, DEC-076)."""
    directory = _spool(tmp_path)

    assert _run(_stream(_IDLE_PAYLOAD), directory, provider="opencode") == 0

    assert FileConversationMarks(directory).latest("s-42") == "ses_01ABC"
    (path,) = _records(directory)
    assert json.loads(path.read_text())["session_id"] == "s-42"
    assert "ses_01ABC" not in path.read_text()


@pytest.mark.parametrize("owner", ["claude-turn-1", None])
def test_an_opencode_idle_inside_another_agents_running_turn_marks_nothing(
    tmp_path: Path, owner: str | None
) -> None:
    """A nested `opencode run`, started by a tool inside a Claude or Codex turn, inherits the
    pane's session and loads the global plugin. Its idle must not replace the parent's
    conversation: the owner rule (DEC-127) -- only the agent whose turn holds the session marks
    it. OpenCode keeps no turn marker of its own, so any marker is another agent's turn."""
    directory = _spool(tmp_path)
    FileConversationMarks(directory).record("s-42", "claude-conversation")
    FileTurnMarkers(directory).start("s-42", owner=owner)

    assert _run(_stream(_IDLE_PAYLOAD), directory, provider="opencode") == 0

    assert FileConversationMarks(directory).latest("s-42") == "claude-conversation"
    assert len(_records(directory)) == 1


@pytest.mark.parametrize("value", ["-x", "x" * 200, 7, None, "has space"])
def test_an_opencode_idle_with_no_usable_id_marks_nothing_and_keeps_its_record(
    tmp_path: Path, value: object
) -> None:
    directory = _spool(tmp_path)

    assert (
        _run(_stream({**_IDLE_PAYLOAD, "session_id": value}), directory, provider="opencode") == 0
    )

    assert FileConversationMarks(directory).sessions() == ()
    assert len(_records(directory)) == 1


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_finished_turn_of_another_provider_marks_no_conversation(
    provider: str, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    assert _run(_stream(_STOP_PAYLOAD), directory, provider=provider) == 0

    assert FileConversationMarks(directory).sessions() == ()


# --- the meaning travels in the record, and turns follow the licence (BL-131) -------------


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        (_STOP_PAYLOAD, "completed"),
        ({"hook_event_name": "StopFailure", "error": "rate_limit"}, "limit_reached"),
        ({"hook_event_name": "StopFailure", "error": "max_output_tokens"}, "output_limit"),
        (
            {"hook_event_name": "Notification", "notification_type": "agent_needs_input"},
            "needs_answer",
        ),
        ({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}, "needs_answer"),
    ],
)
def test_a_claude_record_carries_what_its_event_means(
    payload: dict[str, Any], kind: str, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    _run(_stream(payload), directory)

    record = _record(directory)
    assert (record["kind"], record["confidence"]) == (kind, "reported")


@pytest.mark.parametrize(
    "payload",
    [
        {"hook_event_name": "Notification", "notification_type": "permission_prompt"},
        {"hook_event_name": "Notification", "notification_type": "idle_prompt"},
        {"hook_event_name": "SessionEnd", "reason": "logout"},
    ],
)
def test_an_event_its_licence_gives_no_meaning_writes_no_record(
    payload: dict[str, Any], tmp_path: Path
) -> None:
    """Until BL-131 each of these was spooled and then dropped by the drain."""
    directory = _spool(tmp_path)

    _run(_stream(payload), directory)

    assert _records(directory) == []


@pytest.mark.parametrize("error", [{"error": "authentication_failed"}, {}])
def test_a_failure_that_names_no_limit_only_ends_a_pause(
    error: dict[str, Any], tmp_path: Path
) -> None:
    """The service drops it unless the session is paused (`test_paused_turn_hold.py`)."""
    directory = _spool(tmp_path)

    _run(_stream({"hook_event_name": "StopFailure", **error}), directory)

    record = _record(directory)
    assert (record["kind"], record["ends_pause"]) == ("interrupted", True)


def test_the_agents_view_notice_is_led_by_where_it_came_from(tmp_path: Path) -> None:
    from remote_agents.adapters.agents.claude.hooks import AGENTS_VIEW

    directory = _spool(tmp_path)
    payload = {
        "hook_event_name": "Notification",
        "notification_type": "agent_needs_input",
        "message": "build needs your input: pick a branch",
    }

    _run(_stream(payload), directory)

    assert _record(directory)["detail"] == f"{AGENTS_VIEW}: build needs your input: pick a branch"


@pytest.mark.parametrize(
    ("provider", "payload", "kind"),
    [
        ("codex", {"hook_event_name": "Stop", "last_assistant_message": "x"}, "completed"),
        ("opencode", {"hook_event_name": "session.idle"}, "completed"),
        ("opencode", {"hook_event_name": "permission.asked", "permission": "bash"}, "needs_answer"),
    ],
)
def test_every_provider_writes_its_licences_meaning(
    provider: str, payload: dict[str, Any], kind: str, tmp_path: Path
) -> None:
    directory = _spool(tmp_path)

    _run(_stream(payload), directory, provider=provider)

    assert _record(directory)["kind"] == kind


def _invented_licence():
    """A provider whose events no shared constant names, so only its licence can mark turns."""
    from types import MappingProxyType

    from remote_agents.ports.agent_activity import ActivityKind, ActivitySource
    from remote_agents.ports.provider_descriptor import EventLicence, HookLicence, TurnEdge

    return HookLicence(
        events=MappingProxyType(
            {
                "begin.turn": EventLicence(turn=TurnEdge.STARTS),
                "end.turn": EventLicence(kind=ActivityKind.COMPLETED, turn=TurnEdge.ENDS),
            }
        ),
        source=ActivitySource.HOOK_EXCLUSIVE,
        reports=frozenset({ActivityKind.COMPLETED}),
    )


def test_a_turn_starts_and_ends_on_the_events_the_licence_names(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    licence = _invented_licence()
    agent = "f4020001-e712-4832-9fc8-dd28d38d5b8a"

    _run(_as(agent, {"hook_event_name": "begin.turn"}), directory, licence=lambda: licence)
    assert _marker(directory).is_file()
    assert _records(directory) == []

    _run(_as(agent, {"hook_event_name": "end.turn"}), directory, licence=lambda: licence)
    assert not _marker(directory).exists()
    (written,) = _records(directory)
    assert json.loads(written.read_text(encoding="utf-8"))["kind"] == "completed"


def test_names_another_provider_spells_mark_no_turn_under_this_licence(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    licence = _invented_licence()

    _run(_stream(_SUBMIT_PAYLOAD), directory, licence=lambda: licence)

    assert not (directory / "turns").exists()


# Grok Build runs the Claude-format hooks in `~/.claude/settings.json` too, and spells each
# event in both cases (measured 2026-12-07 on 2.0.13, `tests/fixtures/grok_migration/
# lifecycle.json`). Its session-end `Stop` carries `reason: "shutdown"`, so read through
# Claude's licence it would be a finished turn in whichever managed pane Grok ran in.
_GROK_COMMON: dict[str, Any] = {
    "hookEventName": "stop",
    "sessionId": "553aef2f-4607-4cac-a93a-753031f4a376",
    "session_id": "553aef2f-4607-4cac-a93a-753031f4a376",
    "cwd": "/tmp/scratch",
    "workspaceRoot": "/tmp/scratch",
    "permissionMode": "default",
    "permission_mode": "default",
    "timestamp": "2026-12-07T23:10:00Z",
}


def _grok(event: str, **fields: Any) -> dict[str, Any]:
    camel = event[0].lower() + "".join("_" + c.lower() if c.isupper() else c for c in event[1:])
    return {**_GROK_COMMON, "hookEventName": camel, "hook_event_name": event, **fields}


def test_a_claude_stop_still_records_a_completion(tmp_path):
    """The positive control for the Grok cases below: same hook, Claude's own payload."""
    directory = _spool(tmp_path)
    _run(_stream(_STOP_PAYLOAD), directory)
    assert _record(directory)["kind"] == "completed"


@pytest.mark.parametrize(
    "payload",
    [
        _grok("Stop", reason="shutdown", stopHookActive=False, stop_hook_active=False),
        _grok("Stop", reason="end_turn", promptId="p-1", lastAssistantMessage="done"),
        _grok("Notification", notification_type="idle_prompt", notificationType="idle_prompt"),
        _grok("SessionStart"),
    ],
    ids=["quit-stop", "turn-stop", "idle-notification", "session-start"],
)
def test_a_grok_payload_through_the_claude_hook_records_nothing(tmp_path, payload):
    directory = _spool(tmp_path)
    _run(_stream(payload), directory)
    assert _records(directory) == []
    assert FileTurnMarkers(directory).started_at("s-42") is None


def test_a_grok_submit_through_the_claude_hook_starts_no_turn(tmp_path):
    directory = _spool(tmp_path)
    _run(_stream(_grok("UserPromptSubmit", promptId="p-1", prompt="hello")), directory)
    assert FileTurnMarkers(directory).started_at("s-42") is None


def test_a_grok_stop_does_not_end_a_claude_turn_even_past_the_payload_bound(tmp_path):
    directory = _spool(tmp_path)
    _run(_stream({**_STOP_PAYLOAD, "hook_event_name": "UserPromptSubmit"}), directory)
    started = FileTurnMarkers(directory).started_at("s-42")
    assert started is not None
    huge = _grok("Stop", reason="end_turn", lastAssistantMessage="x" * MAXIMUM_PAYLOAD_BYTES)
    _run(_stream(huge), directory)
    assert FileTurnMarkers(directory).started_at("s-42") == started
    assert _records(directory) == []


def test_a_grok_stop_through_the_codex_hook_without_a_roster_records_nothing(tmp_path):
    directory = _spool(tmp_path)
    _run(_stream(_grok("Stop", reason="shutdown")), directory, provider="codex")
    assert _records(directory) == []


def test_a_first_turn_start_leaves_the_conversation_a_restart_resumes(tmp_path) -> None:
    """Repair 2.3: the start names the conversation, so a turn lost before its end is resumable."""
    directory = _spool(tmp_path)
    _opencode_roster(directory, RosterEntry("s-42", "/work", datetime.now(UTC), None, "ses_first"))

    assert (
        _run(
            _stream(
                {
                    "hook_event_name": "session.execution.started",
                    "session_id": "ses_first",
                    "event_id": "evt_first",
                }
            ),
            directory,
            provider="opencode",
        )
        == 0
    )

    assert FileConversationMarks(directory).latest("s-42") == "ses_first"
    assert _records(directory) == [], "a start announces nothing"


def test_a_start_inside_another_agents_running_turn_marks_no_conversation(tmp_path) -> None:
    """The owner guard is unchanged: a nested run cannot adopt the parent's conversation."""
    directory = _spool(tmp_path)
    _opencode_roster(directory, RosterEntry("s-42", "/work", datetime.now(UTC), None, "ses_nested"))
    FileConversationMarks(directory).record("s-42", "claude-conversation")
    FileTurnMarkers(directory).start("s-42", owner="claude-owner")

    assert (
        _run(
            _stream(
                {
                    "hook_event_name": "session.execution.started",
                    "session_id": "ses_nested",
                    "event_id": "evt_nested",
                }
            ),
            directory,
            provider="opencode",
        )
        == 0
    )

    assert FileConversationMarks(directory).latest("s-42") == "claude-conversation"


# -- OpenCode's roster split: legacy v1 pane events vs v2 exact conversation owner --


def _opencode_roster(directory: Path, *entries: RosterEntry) -> None:
    write_roster(roster_path(directory, "opencode"), entries)


_OC_SESSION = "ra-opencode_1"
_OC_ROOT = "ses_root-fixture"
_OC_OTHER = "ra-opencode_2"


def test_opencode_v1_events_are_not_silenced_by_the_roster(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _opencode_roster(
        directory,
        RosterEntry(
            _OC_SESSION,
            str(tmp_path.resolve()),
            datetime(2026, 12, 16, tzinfo=UTC),
            None,
            _OC_ROOT,
        ),
    )
    assert (
        _run(
            _stream({"hook_event_name": "permission.asked", "permission": "bash"}),
            directory,
            _OC_SESSION,
            provider="opencode",
        )
        == 0
    )
    assert (
        _run(
            _stream({"hook_event_name": "session.idle", "session_id": "ses_v1"}),
            directory,
            _OC_SESSION,
            provider="opencode",
        )
        == 0
    )
    records = [_read(path) for path in _records(directory)]
    assert sorted((r["session_id"], r["kind"]) for r in records) == [
        (_OC_SESSION, "completed"),
        (_OC_SESSION, "needs_answer"),
    ]
    assert FileConversationMarks(directory).latest(_OC_SESSION) == "ses_v1"


def test_opencode_v1_event_from_an_unrostered_pane_is_dropped(tmp_path: Path) -> None:
    directory = _spool(tmp_path)
    _opencode_roster(
        directory,
        RosterEntry(
            _OC_SESSION,
            str(tmp_path.resolve()),
            datetime(2026, 12, 16, tzinfo=UTC),
            None,
            _OC_ROOT,
        ),
    )
    stale = "ra-predecessor"
    assert (
        _run(
            _stream({"hook_event_name": "permission.asked", "permission": "bash"}),
            directory,
            stale,
            provider="opencode",
        )
        == 0
    )
    assert (
        _run(
            _stream({"hook_event_name": "session.idle", "session_id": "ses_v1"}),
            directory,
            stale,
            provider="opencode",
        )
        == 0
    )
    assert _records(directory) == []
    assert FileConversationMarks(directory).latest(stale) is None


def test_opencode_v2_event_uses_the_exact_current_conversation_owner(tmp_path: Path) -> None:
    from remote_agents.adapters.agents.turn_markers import FileConversationOwners

    directory = _spool(tmp_path)
    _opencode_roster(
        directory,
        RosterEntry(
            _OC_SESSION,
            str(tmp_path.resolve()),
            datetime(2026, 12, 16, tzinfo=UTC),
            _OC_ROOT,
            _OC_ROOT,
        ),
        RosterEntry(
            _OC_OTHER,
            str(tmp_path.resolve()),
            datetime(2026, 12, 16, 1, tzinfo=UTC),
            _OC_ROOT,
            _OC_ROOT,
        ),
    )
    assert FileConversationOwners(directory).record(_OC_ROOT, _OC_OTHER)
    assert (
        _run(
            _stream(
                {
                    "hook_event_name": "session.execution.succeeded",
                    "session_id": _OC_ROOT,
                    "event_id": "evt_words",
                    "detail": "words",
                }
            ),
            directory,
            _OC_SESSION,
            provider="opencode",
        )
        == 0
    )
    (record_path,) = _records(directory)
    record = _read(record_path)
    assert record["session_id"] == _OC_OTHER
    assert FileConversationMarks(directory).latest(_OC_OTHER) == _OC_ROOT
    assert FileConversationMarks(directory).latest(_OC_SESSION) is None


# -- one provider event, delivered by every copy of the plugin a shared server loaded --


def _opencode_spool(tmp_path: Path) -> Path:
    directory = _spool(tmp_path)
    write_roster(
        roster_path(directory, "opencode"),
        [RosterEntry("managed", "/work", datetime.now(UTC), None, "ses_root")],
    )
    return directory


def _v2(event: str, event_id: object = None, **fields: object) -> dict[str, object]:
    named = {"hook_event_name": event, "session_id": "ses_root"} | fields
    return named if event_id is None else named | {"event_id": event_id}


def _written(directory: Path) -> list[dict[str, Any]]:
    return [_read(path) for path in _records(directory)]


def _deliver(directory: Path, payload: dict[str, object], **overrides: object) -> None:
    assert _run(_stream(payload), directory, None, "opencode", **overrides) == 0


class _CountedMarkers(FileTurnMarkers):
    """The real markers, counting the changes asked of them."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.changes: list[str] = []

    def start(self, session_id: str, owner: str | None = None) -> None:
        self.changes.append("start")
        super().start(session_id, owner=owner)

    def end_if_owned_by(self, session_id: str, owner: object) -> None:
        self.changes.append("end")
        super().end_if_owned_by(session_id, owner)


def _three_at_once(directory: Path, payload: dict[str, object], markers: FileTurnMarkers) -> None:
    together = threading.Barrier(3)

    def deliver() -> None:
        together.wait(timeout=10)
        _deliver(directory, payload, markers=markers)

    workers = [threading.Thread(target=deliver) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive()


def test_three_copies_of_one_event_make_one_record_and_one_marker_change(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)
    markers = _CountedMarkers(directory)

    _three_at_once(directory, _v2("session.execution.started", "evt_1"), markers)
    _three_at_once(directory, _v2("session.execution.succeeded", "evt_2", detail="done"), markers)

    assert markers.changes == ["start", "end"]
    assert [record["detail"] for record in _written(directory)] == ["done"]


def test_a_late_copy_of_a_start_does_not_reopen_the_finished_turn(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)

    _deliver(directory, _v2("session.execution.started", "evt_1"))
    assert FileTurnMarkers(directory).started_at("managed") is not None
    _deliver(directory, _v2("session.execution.succeeded", "evt_2"))
    _deliver(directory, _v2("session.execution.started", "evt_1"))

    assert FileTurnMarkers(directory).started_at("managed") is None


def test_two_events_with_the_same_words_make_two_written(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)

    for event_id, second in (("evt_1", 1), ("evt_2", 2)):
        _deliver(
            directory,
            _v2("permission.asked", event_id, permission="shell", detail="echo same"),
            now=_clock(datetime(2026, 12, 17, 10, 0, second, tzinfo=UTC)),
        )

    assert [record["detail"] for record in _written(directory)] == ["echo same"] * 2


@pytest.mark.parametrize("event_id", ["", 7, ["evt_1"], "x" * 300])
def test_a_v2_event_without_a_usable_id_moves_nothing_and_records_nothing(
    tmp_path: Path, event_id: object
) -> None:
    """Counting it would mean counting it once per copy."""
    directory = _opencode_spool(tmp_path)

    _deliver(directory, _v2("session.execution.started", event_id))
    _deliver(directory, _v2("permission.asked", event_id, permission="shell"))

    assert FileTurnMarkers(directory).started_at("managed") is None
    assert _written(directory) == []


@pytest.mark.parametrize("shared", [False, True])
def test_an_older_plugins_event_counts_only_on_a_private_server(
    tmp_path: Path, shared: bool
) -> None:
    """It sends no id. A private server loads one copy, so there is nothing to count twice."""
    directory = _spool(tmp_path)
    session = SessionId.new()
    write_roster(
        roster_path(directory, "opencode"),
        [RosterEntry(str(session), "/work", datetime.now(UTC), None, "ses_root")],
    )
    if shared:
        binding = binding_path(directory.parent, session)
        binding.parent.mkdir(mode=0o700)
        binding.write_text("{}", encoding="utf-8")

    _deliver(directory, _v2("session.execution.started"))
    assert (FileTurnMarkers(directory).started_at(str(session)) is None) is shared
    _deliver(directory, _v2("session.execution.succeeded", detail="done"))

    assert [record["detail"] for record in _written(directory)] == ([] if shared else ["done"])


def test_an_event_that_cannot_be_claimed_is_lost_and_never_doubled(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)
    (directory / "events").write_text("not a directory", encoding="utf-8")

    for _ in range(3):
        _deliver(directory, _v2("permission.asked", "evt_1", permission="shell"))

    assert _written(directory) == []


def test_an_event_of_no_managed_conversation_claims_nothing(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)

    _deliver(directory, _v2("permission.asked", "evt_1") | {"session_id": "ses_owner"})

    assert not (directory / "events").exists()


def test_a_claim_keeps_no_trace_of_the_providers_id(tmp_path: Path) -> None:
    directory = _opencode_spool(tmp_path)

    _deliver(directory, _v2("permission.asked", "evt_private", permission="shell"))

    claims = [path for path in (directory / "events").iterdir() if path.name != ".pruned"]
    assert len(claims) == 1
    assert "evt_private" not in claims[0].name
    assert claims[0].read_bytes() == b""
    assert stat.S_IMODE(claims[0].stat().st_mode) == 0o600
    assert all("evt_private" not in json.dumps(record) for record in _written(directory))


def test_a_v1_event_needs_no_id(tmp_path: Path) -> None:
    """OpenCode 1 runs one copy of the plugin in its own pane, and sends none."""
    directory = _opencode_spool(tmp_path)

    _run(
        _stream({"hook_event_name": "permission.asked", "permission": "bash"}),
        directory,
        "managed",
        "opencode",
    )

    assert len(_written(directory)) == 1


def test_another_providers_repeated_event_is_still_two_written(tmp_path: Path) -> None:
    directory = _spool(tmp_path)

    for second in (1, 2):
        _run(
            _stream(_STOP_PAYLOAD | {"event_id": "evt_1"}),
            directory,
            now=_clock(datetime(2026, 12, 17, 10, 0, second, tzinfo=UTC)),
        )

    assert len(_written(directory)) == 2
    assert not (directory / "events").exists()


def test_before_any_roster_a_leaked_identity_claims_no_other_conversations_event(
    tmp_path: Path,
) -> None:
    """A shared server may carry the pane that started it; its event still names its own."""
    directory = _spool(tmp_path)
    leaked = {SESSION_ID_VARIABLE: "s-42", "REMOTE_AGENTS_OPENCODE_SESSION": "ses_a"}

    def deliver(conversation: str, event_id: str) -> None:
        payload = _v2("permission.asked", event_id, permission="shell")
        spool_agent_event(
            _stream(payload | {"session_id": conversation}),
            activity_directory=directory,
            environment=leaked,
            now=_clock(),
            licence=lambda: hook_licence("opencode"),
            hook_name="opencode",
        )

    deliver("ses_owners", "evt_1")
    assert _written(directory) == []
    deliver("ses_a", "evt_2")
    assert [record["session_id"] for record in _written(directory)] == ["s-42"]
