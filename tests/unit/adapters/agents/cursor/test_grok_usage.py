"""Grok's plan usage, read through Grok's own CLI once the Cursor login is unusable (OD-1).

The reader is driven with a fake `locate` and a fake `run`, so every case asserts exactly
which commands ran, with which environment, and what the surfaces are handed. The JSON shape
is the one `grok usage --json` printed on 2.0.13 for this account on 2026-12-08
(`proof/2026-12-07-grok-build-migration-plan/stage-4/premise.md`, Premise 2), with the
figure replaced.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.grok_usage import GrokUsageReader
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote

CURSOR = ProfileId("cursor-agent")
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
GROK_PATH = "/opt/grok/agent-host-2.0.13-linux-x86_64"
LEGACY_PATH = "/home/u/.local/share/cursor-agent/versions/2026.12.04-3564be9/cursor-agent"


def usage_document(**overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "status": "ok",
        "plan": "Pro",
        "period": "monthly",
        "usedPercent": 42.5,
        "resetsAt": "2027-01-01T23:28:25Z",
        "payAsYouGo": {"mode": "disabled"},
        "partialFailure": None,
    }
    document.update(overrides)
    return document


@dataclass
class FakeRun:
    """Answers `--version` and `usage --json` like the program at the located path would."""

    version: bytes = b"grok 2.0.13 (c886b8920efa, public 1.0.104) [unified]\n"
    usage: tuple[int, bytes, bytes] = (0, json.dumps(usage_document()).encode(), b"")
    raises: BaseException | None = None
    calls: list[tuple[tuple[str, ...], float, dict[str, str]]] = field(default_factory=list)

    def __call__(
        self, argv: tuple[str, ...], timeout: float, env: dict[str, str]
    ) -> tuple[int, bytes, bytes]:
        self.calls.append((argv, timeout, env))
        if argv[1:] == ("--version",):
            return 0, self.version, b""
        if self.raises is not None:
            raise self.raises
        return self.usage


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at

    def step(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def reader(
    run: FakeRun, *, path: str | None = GROK_PATH, now: object = None, home: Path | None = None
) -> GrokUsageReader:
    return GrokUsageReader(
        home=home or Path("/home/u"),
        locate=lambda: path,
        run=run,
        now=now or (lambda: NOW),
    )


def test_a_grok_reading_is_one_month_window_stamped_live_and_dated_now() -> None:
    answer = reader(FakeRun()).limits()

    assert answer is not None
    assert answer.profile_id == CURSOR
    assert answer.absence is None
    assert answer.live is True
    assert answer.observed_at == NOW
    assert answer.stale_source == "Grok usage"
    (month,) = answer.windows
    assert month.label == "month"
    assert month.used_percent == 42.5
    assert month.resets_at == datetime(2027, 1, 1, 23, 28, 25, tzinfo=UTC)
    assert month.parts == (), "Grok states no pool split; none is invented"


def test_both_commands_run_the_one_located_program_with_a_minimal_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not-for-grok")
    run = FakeRun()

    reader(run, home=Path("/home/owner")).limits()

    assert [argv for argv, _, _ in run.calls] == [
        (GROK_PATH, "--version"),
        (GROK_PATH, "usage", "--json"),
    ]
    for _, timeout, env in run.calls:
        assert env == {"HOME": "/home/owner", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        assert 0 < timeout <= 30


def test_no_cursor_agent_on_the_path_is_not_applicable_and_runs_nothing() -> None:
    run = FakeRun()

    assert reader(run, path=None).limits() is None
    assert run.calls == []


@pytest.mark.parametrize(
    "version",
    [
        b"2026.12.04-3564be9\n",
        b"",
        b"grok\n",
        b"cursor 2.0.13\n",
        b"Usage: something else\n",
    ],
)
def test_a_program_that_is_not_grok_is_not_applicable_and_usage_is_never_run(
    version: bytes,
) -> None:
    """Legacy Cursor has no `usage` command: run as one, the word could become a prompt."""
    run = FakeRun(version=version)

    assert reader(run, path=LEGACY_PATH).limits() is None
    assert [argv[1:] for argv, _, _ in run.calls] == [("--version",)]


def test_a_signed_out_grok_says_to_sign_in() -> None:
    run = FakeRun(usage=(1, b"", b"\nError: Not signed in. To authenticate without a browser"))

    answer = reader(run).limits()

    assert answer is not None
    assert answer.absence is LimitsAbsence.UNREADABLE
    assert answer.note is LimitsNote.SIGN_IN
    assert answer.stale_source == "Grok usage"
    assert answer.windows == ()


@pytest.mark.parametrize(
    "usage",
    [
        (1, b"", b"Error: network unreachable"),
        (0, b"not json", b""),
        (0, b"[]", b""),
        (0, json.dumps(usage_document(status="error")).encode(), b""),
        (0, json.dumps(usage_document(period="weekly")).encode(), b""),
        (0, json.dumps(usage_document(usedPercent=101)).encode(), b""),
        (0, json.dumps(usage_document(usedPercent=-1)).encode(), b""),
        (0, json.dumps(usage_document(usedPercent="9.9")).encode(), b""),
        (0, json.dumps(usage_document(usedPercent=True)).encode(), b""),
        (0, json.dumps(usage_document(partialFailure={"what": "x"})).encode(), b""),
        (0, json.dumps({"status": "ok"}).encode(), b""),
        (0, b"{" * 100_000, b""),
        (0, b" " * (70 * 1024), b""),
    ],
)
def test_anything_but_a_whole_ok_answer_is_unreadable_never_a_guess(
    usage: tuple[int, bytes, bytes],
) -> None:
    answer = reader(FakeRun(usage=usage)).limits()

    assert answer is not None
    assert answer.absence is LimitsAbsence.UNREADABLE
    assert answer.note is None
    assert answer.windows == ()


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(("grok",), 15), OSError("exec format error"), ValueError("x")],
)
def test_a_command_that_fails_to_run_is_unreadable(error: BaseException) -> None:
    answer = reader(FakeRun(raises=error)).limits()

    assert answer is not None
    assert answer.absence is LimitsAbsence.UNREADABLE


def test_a_missing_reset_keeps_the_figure_without_a_countdown() -> None:
    document = usage_document()
    del document["resetsAt"]
    answer = reader(FakeRun(usage=(0, json.dumps(document).encode(), b""))).limits()

    assert answer is not None
    (month,) = answer.windows
    assert month.resets_at is None


def test_a_cycle_that_already_ended_is_no_reading_not_an_aged_window() -> None:
    usage = (0, json.dumps(usage_document(resetsAt="2026-11-01T00:00:00Z")).encode(), b"")
    answer = reader(FakeRun(usage=usage)).limits()

    assert answer is not None
    assert answer.absence is LimitsAbsence.NO_READING
    assert answer.windows == ()


def test_an_answer_is_remembered_for_a_minute_then_asked_for_again() -> None:
    clock = Clock()
    run = FakeRun()
    grok = reader(run, now=clock)

    grok.limits()
    clock.step(59)
    grok.limits()
    assert len(run.calls) == 2, "one --version and one usage inside the minute"

    clock.step(2)
    grok.limits()
    assert len(run.calls) == 4


def test_a_slow_answer_is_remembered_for_a_minute_from_when_it_landed() -> None:
    """Stamped with the landing time, not the ask (Stage 4 review, 2026-12-08): a 40 s run
    stamped at its ask would expire 20 s after it landed and send the next reader waiting."""
    clock = Clock()

    class Slow(FakeRun):
        def __call__(self, argv, timeout, env):
            if argv[1:] == ("usage", "--json"):
                clock.step(40)
            return super().__call__(argv, timeout, env)

    run = Slow()
    grok = reader(run, now=clock)

    grok.limits()
    clock.step(50)
    grok.limits()

    assert len(run.calls) == 2, "50 s after it landed, the answer still serves"


def test_a_failure_and_a_not_grok_answer_are_remembered_for_a_minute_too() -> None:
    clock = Clock()
    failing = FakeRun(usage=(1, b"", b"boom"))
    grok = reader(failing, now=clock)
    grok.limits()
    grok.limits()
    assert len(failing.calls) == 2

    legacy = FakeRun(version=b"2026.12.04-3564be9\n")
    not_grok = reader(legacy, now=clock)
    assert not_grok.limits() is None
    assert not_grok.limits() is None
    assert len(legacy.calls) == 1


def test_a_clock_that_went_backwards_asks_again() -> None:
    clock = Clock()
    run = FakeRun()
    grok = reader(run, now=clock)
    grok.limits()
    clock.step(-5)
    grok.limits()
    assert len(run.calls) == 4


def test_the_default_runner_passes_the_environment_and_bounds_the_output(tmp_path: Path) -> None:
    """The production `run` hands over exactly the environment it was given, closes stdin, runs
    from `/` and reads no more than the bound."""
    from remote_agents.adapters.agents.usage_command import run_bounded

    script = tmp_path / "fake-grok"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "grok 2.0.13 (x) [unified]"; exit 0; fi\n'
        'printf \'{"home":"%s","token":"%s","from":"%s","told":"%s"}\' '
        '"$HOME" "${TELEGRAM_BOT_TOKEN-unset}" "$(pwd)" "$(cat)"\n',
        encoding="utf-8",
    )
    script.chmod(0o700)

    env = {"HOME": "/h", "PATH": "/usr/bin:/bin"}
    code, out, _ = run_bounded((str(script), "usage", "--json"), 5.0, env)

    assert code == 0
    assert json.loads(out) == {"home": "/h", "token": "unset", "from": "/", "told": ""}

    script.write_text("#!/bin/sh\nhead -c 200000 /dev/zero\n", encoding="utf-8")
    assert len(run_bounded((str(script),), 5.0, env)[1]) == 64 * 1024 + 1


def test_a_run_that_overruns_is_killed_with_everything_it_started(tmp_path: Path) -> None:
    """A helper Grok started must not outlive the run: the whole process group is killed."""
    import os
    import time

    from remote_agents.adapters.agents.usage_command import run_bounded

    helper = tmp_path / "helper.pid"
    script = tmp_path / "hangs"
    script.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > {helper}\nsleep 30\n", encoding="utf-8")
    script.chmod(0o700)

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded((str(script),), 0.5, {"PATH": "/usr/bin:/bin"})
    assert time.monotonic() - started < 5
    pid = int(helper.read_text())
    for _ in range(40):
        try:
            os.kill(pid, 0)
            if Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z":
                break
        except (ProcessLookupError, FileNotFoundError):
            # Gone, or reaped between the two looks.
            break
        time.sleep(0.05)
    else:
        os.kill(pid, 9)
        pytest.fail("the helper outlived the run")


def test_a_caller_never_waits_past_its_bound_and_the_late_answer_is_kept() -> None:
    import threading

    from remote_agents.adapters.agents import usage_command

    release = threading.Event()
    runs: list[tuple[str, ...]] = []

    def slow(argv: tuple[str, ...], timeout: float, env: dict[str, str]):
        runs.append(argv[1:])
        if argv[1:] == ("--version",):
            return 0, b"grok 2.0.13 (x) [unified]\n", b""
        release.wait(10)
        return 0, json.dumps(usage_document()).encode(), b""

    grok = GrokUsageReader(locate=lambda: GROK_PATH, run=slow, now=lambda: NOW)
    original = usage_command.WAIT_SECONDS
    usage_command.WAIT_SECONDS = 0.2
    try:
        first = grok.limits()
        second = grok.limits()
    finally:
        usage_command.WAIT_SECONDS = original
    assert first is not None and first.absence is LimitsAbsence.NO_READING
    assert second is not None and second.absence is LimitsAbsence.NO_READING
    assert runs.count(("usage", "--json")) == 1, "one run in flight at a time"

    release.set()
    for _ in range(100):
        if grok._asked._running is None:
            break
        threading.Event().wait(0.05)
    late = grok.limits()
    assert late is not None and late.windows, "the run's answer serves the next read"
    assert runs.count(("usage", "--json")) == 1


def test_the_alias_is_found_on_the_path_and_its_target_is_what_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end on the real locator and runner: a `cursor-agent` symlink on PATH."""
    target = tmp_path / "versions" / "agent-host-2.0.13"
    target.parent.mkdir()
    log = tmp_path / "ran.log"
    target.write_text(
        "#!/bin/sh\n"
        f'echo "$0 $*" >> {log}\n'
        'if [ "$1" = "--version" ]; then echo "grok 2.0.13 (x) [unified]"; exit 0; fi\n'
        f"printf '%s' '{json.dumps(usage_document())}'\n",
        encoding="utf-8",
    )
    target.chmod(0o700)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cursor-agent").symlink_to(target)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    answer = GrokUsageReader(home=tmp_path, now=lambda: NOW).limits()

    assert answer is not None and answer.stale_source == "Grok usage"
    assert [line.split()[0] for line in log.read_text().splitlines()] == [str(target)] * 2
    assert [line.split()[1:] for line in log.read_text().splitlines()] == [
        ["--version"],
        ["usage", "--json"],
    ]


def test_the_alias_a_launch_would_run_is_the_one_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`~/.local/bin` before PATH, as `resolve_profile_executable` launches it."""
    local = tmp_path / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "cursor-agent").write_text('#!/bin/sh\necho "2026.12.04-3564be9"\n', encoding="utf-8")
    (local / "cursor-agent").chmod(0o700)
    on_path = tmp_path / "bin"
    on_path.mkdir()
    (on_path / "cursor-agent").write_text('#!/bin/sh\necho "grok 2.0.13 (x)"\n', encoding="utf-8")
    (on_path / "cursor-agent").chmod(0o700)
    monkeypatch.setenv("PATH", f"{on_path}:/usr/bin:/bin")

    assert GrokUsageReader(home=tmp_path, now=lambda: NOW).limits() is None


def test_no_alias_on_the_path_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    assert GrokUsageReader(home=tmp_path, now=lambda: NOW).limits() is None
