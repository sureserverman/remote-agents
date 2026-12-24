"""Antigravity's limits are read from its own usage command, and only behind the owner's switch."""

from __future__ import annotations

import json
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents import usage_command
from remote_agents.adapters.agents.agy import descriptor
from remote_agents.adapters.agents.agy.limits_source import LIMITS_SOURCE, AgyLimitsSource
from remote_agents.adapters.agents.agy.usage import AgyUsageReader
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote

AGY = ProfileId("agy")
#: The saved answer's limit resets on 2026-01-08 at 09:00.
NOW = datetime(2026, 1, 5, 5, 0, tzinfo=UTC)
SAVED = (Path(__file__).parents[4] / "provider_contract/fixtures/agy/usage.json").read_text()
SIGNED_OUT = (
    b"Error: Please sign in to view account usage. Launch the CLI without arguments to sign in.\n"
)


class Program:
    """`agy usage --json`, and every run of it."""

    def __init__(self, *said: object) -> None:
        self.said = list(said) or [(0, SAVED.encode(), b"")]
        self.calls: list[tuple[tuple[str, ...], float, dict[str, str]]] = []

    def __call__(self, argv, timeout, env):
        self.calls.append((argv, timeout, env))
        said = self.said.pop(0) if len(self.said) > 1 else self.said[0]
        if isinstance(said, BaseException):
            raise said
        return said


def a_reader(program: Program, now=lambda: NOW, home=Path("/home/owner")) -> AgyUsageReader:
    return AgyUsageReader(home=home, locate=lambda: "/opt/agy", run=program, now=now)


def changed(**bucket: object) -> dict:
    document = json.loads(SAVED)
    document["command"]["data"]["groups"][0]["buckets"][0].update(bucket)
    return document


def test_the_saved_answer_is_what_is_spent_and_when_it_resets() -> None:
    answer = a_reader(Program()).limits()

    assert answer.profile_id == AGY and answer.absence is None
    (week,) = answer.windows
    assert week.label == "week"
    assert week.used_percent == pytest.approx(35.87655, abs=1e-3), "64 percent of it is left"
    assert week.resets_at == datetime(2026, 1, 8, 9, 0, tzinfo=UTC)
    assert answer.stale_source == "agy usage" and answer.observed_at == NOW
    assert not answer.live, "it starts and lifts no limit stop"


def test_the_program_is_asked_with_nothing_of_the_service_s_own(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not-for-antigravity")
    program = Program()
    a_reader(program).limits()

    ((argv, timeout, env),) = program.calls
    # Without `--log-file` each run leaves a log in Antigravity's own folder.
    assert argv == ("/opt/agy", "--no-server", "--log-file", "/dev/null", "usage", "--json")
    assert timeout == 10
    assert env == {"HOME": "/home/owner", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


@pytest.mark.parametrize("said", [(1, SIGNED_OUT, b""), (1, b"", SIGNED_OUT)])
def test_a_program_with_no_login_says_to_sign_in(said) -> None:
    answer = a_reader(Program(said)).limits()
    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, LimitsNote.SIGN_IN)


def _with_another_group(**bucket: object) -> dict:
    document = json.loads(SAVED)
    (first,) = document["command"]["data"]["groups"]
    second = json.loads(json.dumps(first)) | {"name": "Other Models"}
    second["buckets"][0].update(bucket)
    document["command"]["data"]["groups"].append(second)
    return document


_TWO_WEEKS = json.loads(SAVED)
_TWO_WEEKS["command"]["data"]["groups"][0]["buckets"] *= 2


@pytest.mark.parametrize(
    "said",
    [
        subprocess.TimeoutExpired("agy", 10),
        FileNotFoundError("agy"),
        (1, SAVED.encode(), b"some other error"),
        (0, b"", b""),
        (0, b"Gemini Models\tWeekly Limit Remaining\t64%", b""),
        (0, b" " * usage_command.MAX_OUTPUT_BYTES + SAVED.encode(), b""),
        *(
            (0, json.dumps(document).encode(), b"")
            for document in (
                [],
                {},
                {**json.loads(SAVED), "status": "ERROR"},
                {"status": "SUCCESS", "command": {"data": {"groups": []}}},
                {"status": "SUCCESS", "command": {"data": {"groups": [{"buckets": []}]}}},
                _with_another_group(window="monthly"),
                _with_another_group(remaining_fraction=None),
                _TWO_WEEKS,
                changed(window="monthly"),
                changed(window=["weekly"]),
                changed(remaining_fraction=1.01),
                changed(remaining_fraction=-0.01),
                changed(remaining_fraction="0.6"),
                changed(remaining_fraction=True),
                changed(remaining_fraction=None),
                changed(remaining_fraction=float("nan")),
            )
        ),
    ],
)
def test_anything_but_the_measured_answer_is_unreadable_and_no_figure(said) -> None:
    answer = a_reader(Program(said)).limits()
    assert (answer.absence, answer.windows) == (LimitsAbsence.UNREADABLE, ())
    assert answer.note is None and answer.stale_source == "agy usage"


def test_a_program_that_is_not_there_is_unreadable_and_nothing_is_run() -> None:
    program = Program()
    reader = AgyUsageReader(locate=lambda: None, run=program)
    assert reader.limits().absence is LimitsAbsence.UNREADABLE and not program.calls


def test_a_limit_without_a_reset_keeps_its_figure_and_one_that_passed_goes() -> None:
    said = (0, json.dumps(changed(reset_time=None)).encode(), b"")
    (week,) = a_reader(Program(said)).limits().windows
    assert week.used_percent == pytest.approx(35.87655, abs=1e-3) and week.resets_at is None

    answer = a_reader(Program(), now=lambda: NOW + timedelta(days=9)).limits()
    assert (answer.absence, answer.windows) == (LimitsAbsence.NO_READING, ())


def test_an_answer_serves_for_a_minute() -> None:
    now, program = [NOW], Program()
    reader = a_reader(program, now=lambda: now[0])
    for seconds, runs in ((0, 1), (59, 1), (60, 2)):
        now[0] = NOW + timedelta(seconds=seconds)
        assert reader.limits().windows and len(program.calls) == runs


def test_a_program_slower_than_a_caller_waits_has_no_figure_until_it_answers(monkeypatch) -> None:
    monkeypatch.setattr(usage_command, "WAIT_SECONDS", 0.1)
    release = threading.Event()

    def slow(*_: object) -> tuple[int, bytes, bytes]:
        release.wait(10)
        return 0, SAVED.encode(), b""

    reader = AgyUsageReader(locate=lambda: "/opt/agy", run=slow, now=lambda: NOW)
    early = reader.limits()
    assert (early.absence, early.windows, early.note) == (LimitsAbsence.NO_READING, (), None)

    release.set()
    monkeypatch.setattr(usage_command, "WAIT_SECONDS", 10)
    assert reader.limits().windows


@pytest.mark.parametrize(
    ("left", "spent", "stamp"),
    [(0.1, 90.0, "agy usage, Other Models"), (0.9, 35.87655, "agy usage, Gemini Models")],
)
def test_of_several_groups_the_most_spent_is_shown_and_named(left, spent, stamp) -> None:
    said = (0, json.dumps(_with_another_group(remaining_fraction=left)).encode(), b"")
    answer = a_reader(Program(said)).limits()
    (week,) = answer.windows
    assert (week.used_percent, answer.stale_source) == (pytest.approx(spent, abs=1e-3), stamp)


def test_a_group_s_name_brings_no_line_break_or_control_sign_to_the_screen() -> None:
    document = _with_another_group(remaining_fraction=0.1)
    document["command"]["data"]["groups"][1]["name"] = "Other\n\x1b[31m Models" + "x" * 80
    stamp = a_reader(Program((0, json.dumps(document).encode(), b""))).limits().stale_source
    assert stamp is not None and stamp.isprintable()
    assert stamp.startswith("agy usage, Other[31m Models") and len(stamp) == len("agy usage, ") + 40


def test_a_program_slower_than_the_wait_keeps_its_last_figure_at_every_read(monkeypatch) -> None:
    """Red if a late answer serves one read only: the row then flips every minute."""
    monkeypatch.setattr(usage_command, "WAIT_SECONDS", 0.05)
    now, gate = [NOW], threading.Semaphore(0)

    def slow(*_: object) -> tuple[int, bytes, bytes]:
        assert gate.acquire(timeout=10)
        return 0, SAVED.encode(), b""

    reader = AgyUsageReader(locate=lambda: "/opt/agy", run=slow, now=lambda: now[0])
    assert not reader.limits().windows
    for _ in range(4):
        gate.release()
        reader._asked._running.join(10)
        now[0] += timedelta(seconds=61)
        assert reader.limits().windows

    now[0] += timedelta(seconds=usage_command.STAND_IN_SECONDS)
    assert reader.limits().absence is LimitsAbsence.NO_READING, "an old figure is no present one"
    gate.release()


@pytest.mark.parametrize("value", ["off", "", "on", "usage-api", "agy", None, 1])
def test_with_the_switch_off_the_program_is_never_started(value) -> None:
    program = Program()
    answer = AgyLimitsSource(lambda: value, a_reader(program)).limits()

    assert (answer.absence, answer.note) == (LimitsAbsence.NOT_REPORTED, LimitsNote.OFF)
    assert not program.calls


def test_a_switch_that_cannot_be_read_asks_nothing_and_is_not_called_off() -> None:
    def broken() -> str:
        raise OSError("no such file")

    program = Program()
    answer = AgyLimitsSource(broken, a_reader(program)).limits()
    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, None)
    assert not program.calls


def test_a_set_without_a_switch_does_not_offer_one() -> None:
    program = Program()
    answer = AgyLimitsSource(None, a_reader(program)).limits()
    assert (answer.absence, answer.note) == (LimitsAbsence.NOT_REPORTED, None)
    assert not program.calls


def test_the_switch_is_asked_at_every_read() -> None:
    chosen, program = ["off"], Program()
    source = AgyLimitsSource(lambda: chosen[0], a_reader(program))
    assert not source.limits().windows
    chosen[0] = "usage-command"
    assert source.limits().windows
    chosen[0] = "off"
    assert not source.limits().windows


def test_the_descriptor_runs_the_program_a_launch_would(tmp_path: Path) -> None:
    """End to end on the real locator and runner."""
    program = tmp_path / ".local" / "bin" / "agy"
    program.parent.mkdir(parents=True)
    answer = json.dumps(changed(reset_time=(datetime.now(UTC) + timedelta(days=3)).isoformat()))
    program.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/ran\nprintf '%s' '{answer}'\n")
    program.chmod(0o700)

    for value, ran in (("off", False), ("usage-command", True)):
        usage = descriptor(limits_switch=lambda value=value: value, home=tmp_path).usage
        assert bool(usage.limits().windows) is ran is (tmp_path / "ran").exists()
    assert (tmp_path / "ran").read_text() == "--no-server --log-file /dev/null usage --json\n"


def test_the_switch_starts_nothing_that_its_label_does_not_say() -> None:
    assert LIMITS_SOURCE.default == "off" == LIMITS_SOURCE.cycle[0]
    said = LIMITS_SOURCE.labels["usage-command"], LIMITS_SOURCE.report["usage-command"]
    assert all("agy usage" in words and "Google" in words for words in said)
