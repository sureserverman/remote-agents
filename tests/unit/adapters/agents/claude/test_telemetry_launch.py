"""The telemetry key, a session's token, who holds the port, and what a Claude launch gains."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import stat
from pathlib import Path

import pytest

from remote_agents.adapters.agents.claude.telemetry_launch import telemetry_launch
from remote_agents.ports.session_telemetry import (
    TELEMETRY_HEADER,
    TelemetryLaunchContext,
    hold_port,
    make_key,
    port_held,
    read_key,
    session_token,
    session_told,
)

SESSION = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
CONTENT = (
    "OTEL_LOG_USER_PROMPTS",
    "OTEL_LOG_ASSISTANT_RESPONSES",
    "OTEL_LOG_TOOL_DETAILS",
    "OTEL_LOG_RAW_API_BODIES",
)


@pytest.fixture
def key_path(tmp_path: Path) -> Path:
    return tmp_path / "telemetry.key"


def test_the_key_is_made_once_and_only_its_owner_can_read_it(key_path: Path) -> None:
    before = os.umask(0)
    try:
        key = make_key(key_path)
    finally:
        os.umask(before)

    assert key is not None and len(key) == 32
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert make_key(key_path) == key == read_key(key_path)
    assert list(key_path.parent.iterdir()) == [key_path], "making the key left a file beside it"


def test_two_keys_are_not_the_same(tmp_path: Path) -> None:
    assert make_key(tmp_path / "one") != make_key(tmp_path / "two")


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o644])
def test_a_key_others_can_reach_is_refused_and_left_as_it_is(key_path: Path, mode: int) -> None:
    key = make_key(key_path)
    key_path.chmod(mode)

    assert read_key(key_path) is None
    assert make_key(key_path) is None
    assert key_path.read_bytes() == key


@pytest.mark.parametrize("content", [b"", b"x" * 31, b"x" * 33])
def test_a_key_of_another_length_is_refused(key_path: Path, content: bytes) -> None:
    key_path.write_bytes(content)
    key_path.chmod(0o600)

    assert read_key(key_path) is None
    assert make_key(key_path) is None


def test_a_link_where_the_key_belongs_is_refused(key_path: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    make_key(elsewhere)
    key_path.symlink_to(elsewhere)

    assert read_key(key_path) is None
    assert make_key(key_path) is None


def test_there_is_no_key_until_one_is_made(key_path: Path) -> None:
    assert read_key(key_path) is None


def test_a_token_is_the_session_and_its_hmac(key_path: Path) -> None:
    key = make_key(key_path)

    token = session_token(key, SESSION)

    assert token == f"{SESSION}.{hmac.new(key, SESSION.encode(), hashlib.sha256).hexdigest()}"
    assert session_told(key, token) == SESSION


def test_a_token_names_no_other_session(key_path: Path) -> None:
    key = make_key(key_path)
    digest = session_token(key, SESSION).partition(".")[2]
    of_another_key = session_token(b"k" * 32, SESSION)

    for token in (
        "",
        ".",
        SESSION,
        f"{SESSION}.",
        f"{SESSION}.{digest[:-1]}",
        f"{SESSION}.{digest}0",
        f"{SESSION}.{digest.upper()}",
        f"{OTHER}.{digest}",
        f"../{SESSION}.{digest}",
        f"{SESSION}.é",
        of_another_key,
    ):
        assert session_told(key, token) is None, token


def test_a_token_is_compared_in_constant_time(key_path: Path, monkeypatch) -> None:
    key = make_key(key_path)
    token = session_token(key, SESSION)
    asked = []

    def compare(one, other):
        asked.append((one, other))
        return True

    monkeypatch.setattr("remote_agents.ports.session_telemetry.hmac.compare_digest", compare)

    assert session_told(key, f"{SESSION}.wrong") == SESSION
    assert len(asked) == 1 and token.partition(".")[2].encode() in asked[0]


def test_a_port_is_known_only_while_it_is_held(tmp_path: Path) -> None:
    path = tmp_path / "telemetry.port"
    assert port_held(path) is None

    held = hold_port(path, 4318)
    assert held is not None
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert port_held(path) == 4318
    assert port_held(path) == 4318, "asking must not take it"
    assert hold_port(path, 4319) is None, "two held it"
    assert port_held(path) == 4318

    held.close()
    assert port_held(path) is None
    again = hold_port(path, 5000)
    assert port_held(path) == 5000
    again.close()


def test_a_port_left_by_a_killed_service_is_not_held(tmp_path: Path) -> None:
    path = tmp_path / "telemetry.port"
    path.write_text("4318")
    path.chmod(0o600)

    assert port_held(path) is None


def test_a_held_file_that_names_no_port_answers_none(tmp_path: Path) -> None:
    path = tmp_path / "telemetry.port"
    for content in ("", "80", "70000", "no port", "4318 and more"):
        path.write_text(content)
        with path.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            assert port_held(path) is None, content


def _context(tmp_path: Path) -> TelemetryLaunchContext:
    home, folder = tmp_path / "home", tmp_path / "project"
    for path in (home / ".claude", folder / ".claude"):
        path.mkdir(parents=True)
    return TelemetryLaunchContext(4318, f"{SESSION}.{'a' * 64}", home, folder)


def test_a_launch_gains_exactly_the_variables_of_the_record(tmp_path: Path) -> None:
    context = _context(tmp_path)

    launch = telemetry_launch(context)

    assert launch is not None
    assert dict(launch.environment) == {
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "http://127.0.0.1:4318/v1/logs",
        "OTEL_EXPORTER_OTLP_LOGS_HEADERS": f"{TELEMETRY_HEADER}={context.token}",
        "OTEL_LOGS_EXPORT_INTERVAL": "1000",
    }
    record = Path("docs/acceptance-claude-telemetry.md").read_text(encoding="utf-8")
    for name in (*launch.environment, *CONTENT, "OTEL_EXPORTER_OTLP_LOGS_COMPRESSION"):
        assert f"`{name}`" in record, name


def test_what_exports_words_is_off_on_the_command_line_and_the_token_is_not_there(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)

    launch = telemetry_launch(context)

    flag, settings = launch.arguments
    assert flag == "--settings"
    assert json.loads(settings) == {
        "env": {**dict.fromkeys(CONTENT, "0"), "OTEL_EXPORTER_OTLP_LOGS_COMPRESSION": "none"}
    }
    assert not set(CONTENT) & set(launch.environment)
    assert context.token not in settings and "a" * 64 not in settings
    assert context.token not in repr(launch) and context.token not in repr(context)


@pytest.mark.parametrize(
    "file",
    ["home/.claude/settings.json", "project/.claude/settings.json",
     "project/.claude/settings.local.json"],
)  # fmt: skip
def test_an_owner_who_exports_events_of_their_own_keeps_them(tmp_path: Path, file: str) -> None:
    context = _context(tmp_path)
    (tmp_path / file).write_text(json.dumps({"env": {"OTEL_LOGS_EXPORTER": "otlp"}}))

    assert telemetry_launch(context) is None


@pytest.mark.parametrize(
    "document",
    [{}, {"env": {"OTEL_LOGS_EXPORTER": ""}},
     {"env": {"OTEL_METRICS_EXPORTER": "otlp"}}, {"env": "no table"}, ["no object"]],
)  # fmt: skip
def test_other_settings_stop_nothing(tmp_path: Path, document: object) -> None:
    context = _context(tmp_path)
    (context.home / ".claude" / "settings.json").write_text(json.dumps(document))

    assert telemetry_launch(context) is not None


@pytest.mark.parametrize("special", ["fifo", "endless"])
def test_a_special_file_for_settings_does_not_hold_the_launch(tmp_path: Path, special: str) -> None:
    """A project that was cloned can carry a link to anything."""
    context = _context(tmp_path)
    settings = context.folder / ".claude" / "settings.json"
    if special == "fifo":
        os.mkfifo(settings)
    else:
        settings.symlink_to("/dev/zero")

    assert telemetry_launch(context) is not None


def test_settings_kept_elsewhere_behind_a_link_are_read(tmp_path: Path) -> None:
    context = _context(tmp_path)
    kept = tmp_path / "dotfiles.json"
    kept.write_text(json.dumps({"env": {"OTEL_LOGS_EXPORTER": "otlp"}}))
    (context.home / ".claude" / "settings.json").symlink_to(kept)

    assert telemetry_launch(context) is None
