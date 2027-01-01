"""`doctor` asks the supervisor port whether the service is up, and says which one it asked.

Before this, the liveness probe was a `systemctl` argv spelled out inline in `bootstrap`, so
on a Mac `doctor` reported the service inactive by running a command that is not installed --
a false negative indistinguishable from a stopped service. Routing it through the port makes
the question platform-neutral and the answer attributable.

**Nothing here supplies `launchctl print` output for anything to parse**, and that absence is
the test. `launchctl(1)` documents that output as not API ("Do NOT rely on the structure"), so
liveness is the exit status and only the exit status; a fixture carrying fake `print` text
would be the first step toward code that reads it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_set import AGENT_IDS

from remote_agents.adapters.agents.registry import (
    default_settings_path,
    install_agent_hooks,
)
from remote_agents.adapters.supervisor.launchd import LaunchdSupervisor
from remote_agents.adapters.supervisor.systemd import SystemdSupervisor
from remote_agents.bootstrap import main
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ProfileCompatibility
from remote_agents.ports.service_supervisor import LivenessMeaning, SupervisorKind


class _DoctorPaths:
    """The `ProductionPaths` stand-in, carrying a real 0600 credential file `doctor` parses."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.home = config_path.parent
        self.environment_path = config_path.parent / "telegram.env"
        self.account_keys_path = config_path.parent / "account-keys.json"
        self.telemetry_port_path = config_path.parent / "telemetry.port"
        self.environment_path.write_text(
            "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=test-token\n"
            "REMOTE_AGENTS_OWNER_USER_ID=7\n"
            "REMOTE_AGENTS_OWNER_CHAT_ID=11\n",
            encoding="utf-8",
        )
        self.environment_path.chmod(0o600)

    def require_private_environment(self) -> Path:
        return self.environment_path


def _compatibility(profile_id: str) -> ProfileCompatibility:
    return ProfileCompatibility(ProfileId(profile_id), True, "1.2.3", "AVAILABLE", None)


def _arrange(tmp_path, monkeypatch, supervisor, *, liveness_exit_zero: bool) -> list[tuple]:
    """Wire `doctor` over one injected supervisor, faking only the *exit status* of its probe.

    Returns the argv list every `_command_succeeds` call was made with, so a test can assert
    which command was actually run rather than trusting that the right one was chosen.
    """
    config = tmp_path / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    paths = _DoctorPaths(config)
    invoked: list[tuple] = []

    def _fake_command_succeeds(argv: tuple[str, ...]) -> bool:
        invoked.append(tuple(argv))
        # Keyed on the argv rather than answering everything the same way: tmux's probe goes
        # through this helper too, so a blanket False would fail a component this test says
        # nothing about and make the assertion about `service` unreadable.
        if tuple(argv) == tuple(supervisor.liveness_command()):
            return liveness_exit_zero
        return True

    monkeypatch.setattr("remote_agents.bootstrap.ProductionPaths.for_home", lambda _home: paths)
    monkeypatch.setattr(
        "remote_agents.bootstrap.database_is_ready", lambda _path, _migrations=None: True
    )
    monkeypatch.setattr("remote_agents.bootstrap._command_succeeds", _fake_command_succeeds)
    monkeypatch.setattr("remote_agents.bootstrap._supervisor_for_host", lambda: supervisor)
    # Each reading runs the agent's real program (`test_doctor_remote_control.py` covers them).
    monkeypatch.setattr(
        "remote_agents.bootstrap._remote_control_lines", lambda _paths: {"example": "off"}
    )
    monkeypatch.setattr("remote_agents.bootstrap._typed_again", tuple)
    monkeypatch.setattr("remote_agents.bootstrap._heard_from_daemon", dict)
    monkeypatch.setattr(
        "remote_agents.bootstrap._telegram_credentials_are_private", lambda _paths: True
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr(
        "remote_agents.composition.backend.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr("remote_agents.composition.backend.build_catalogue", lambda *_a, **_k: ())
    monkeypatch.setattr(
        "remote_agents.bootstrap.probe_profiles",
        lambda *_a, **_k: tuple(_compatibility(name) for name in AGENT_IDS),
    )
    monkeypatch.setattr(
        "remote_agents.composition.tui.probe_profiles",
        lambda *_a, **_k: tuple(_compatibility(name) for name in AGENT_IDS),
    )
    return invoked


_SUPERVISORS = (
    pytest.param(
        SystemdSupervisor(interpreter=Path("/opt/ra/bin/python3"), home=Path("/home/tester")),
        SupervisorKind.SYSTEMD,
        id="systemd",
    ),
    pytest.param(
        LaunchdSupervisor(
            interpreter=Path("/opt/ra/bin/python3"),
            home=Path("/Users/tester"),
            uid=501,
            homebrew_prefix=lambda: None,
        ),
        SupervisorKind.LAUNCHD,
        id="launchd",
    ),
)


@pytest.mark.parametrize(("supervisor", "kind"), _SUPERVISORS)
def test_doctor_reports_the_service_up_when_the_probe_exits_zero(
    tmp_path, monkeypatch, capsys, supervisor, kind
) -> None:
    """Zero exit means up, on either supervisor, with no output consulted to decide it."""
    invoked = _arrange(tmp_path, monkeypatch, supervisor, liveness_exit_zero=True)

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["components"]["service"] == {"status": "healthy", "reason": None}
    assert tuple(supervisor.liveness_command()) in invoked


@pytest.mark.parametrize(("supervisor", "kind"), _SUPERVISORS)
def test_doctor_reports_the_service_down_when_the_probe_exits_non_zero(
    tmp_path, monkeypatch, capsys, supervisor, kind
) -> None:
    """A non-zero exit is the whole signal -- the same one systemd and launchd both give."""
    invoked = _arrange(tmp_path, monkeypatch, supervisor, liveness_exit_zero=False)

    # Exit stays 0: on the config-readable path `doctor` reports rather than gates, and this
    # task is not the place to change that contract. The report is the assertion.
    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["components"]["service"] == {
        "status": "degraded",
        "reason": "service_inactive",
    }
    assert report["healthy"] is False
    assert tuple(supervisor.liveness_command()) in invoked


@pytest.mark.parametrize(("supervisor", "kind"), _SUPERVISORS)
def test_doctor_names_the_supervisor_it_asked(
    tmp_path, monkeypatch, capsys, supervisor, kind
) -> None:
    """An operator reading the report can tell which supervisor answered.

    Without it a false negative reads identically on both platforms: "service inactive" from a
    `systemctl` that is not installed says nothing about the service, and everything about the
    probe.
    """
    _arrange(tmp_path, monkeypatch, supervisor, liveness_exit_zero=True)

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["service_supervisor"] == kind.value


def test_doctor_runs_the_ported_liveness_argv_and_nothing_systemd_specific_on_a_mac(
    tmp_path, monkeypatch, capsys
) -> None:
    """The regression this task closes: no `systemctl` is run when the host is a launchd host."""
    launchd = LaunchdSupervisor(
        interpreter=Path("/opt/ra/bin/python3"),
        home=Path("/Users/tester"),
        uid=501,
        homebrew_prefix=lambda: None,
    )
    invoked = _arrange(tmp_path, monkeypatch, launchd, liveness_exit_zero=True)

    assert main(["doctor", "--json"]) == 0

    capsys.readouterr()
    assert not any("systemctl" in argv[0] for argv in invoked), invoked
    assert ("pgrep", "-U", "501", "-f", "remote-agents serve") in invoked


@pytest.mark.parametrize(
    ("supervisor", "meaning"),
    [
        pytest.param(_SUPERVISORS[0].values[0], LivenessMeaning.RUNNING, id="systemd"),
        pytest.param(_SUPERVISORS[1].values[0], LivenessMeaning.RUNNING, id="launchd"),
    ],
)
def test_doctor_says_what_a_green_service_component_actually_establishes(
    tmp_path, monkeypatch, capsys, supervisor, meaning
) -> None:
    """A green `service` is not the same sentence on both supervisors, so the report says which.

    Both adapters currently answer "running" -- systemd via `is-active --quiet`, launchd via
    `pgrep`, which replaced `launchctl print` precisely because `print` exits zero for any
    *bootstrapped* job, including one that exited and is deliberately not being restarted. The
    field is reported rather than assumed because that agreement is a fact about today's two
    adapters, not a guarantee of the port: a supervisor able to confirm only registration would
    say so here instead of being read as "healthy".
    """
    _arrange(tmp_path, monkeypatch, supervisor, liveness_exit_zero=True)

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["components"]["service"]["status"] == "healthy"
    assert report["service_liveness_meaning"] == meaning.value


def test_both_supervisors_now_answer_the_same_liveness_question() -> None:
    """Parity is the goal, and `LivenessMeaning` is what makes it a claim rather than a hope.

    The two used to differ: `launchctl print` could only report "registered", so a green
    service on a Mac meant less than the same word on Linux. Switching the launchd probe to
    `pgrep` -- which answers by exit status and so keeps the no-parsing rule -- made both
    genuinely answer "running".

    `REGISTERED` stays in the vocabulary rather than being deleted now that nothing returns it.
    It is what a future adapter whose supervisor can only confirm registration would have to
    declare, and declaring it is exactly what stops such an adapter passing itself off as
    equivalent -- which is the failure this member was added to surface.
    """
    systemd, launchd = (parameters.values[0] for parameters in _SUPERVISORS)

    assert systemd.liveness_meaning is LivenessMeaning.RUNNING
    assert launchd.liveness_meaning is LivenessMeaning.RUNNING
    assert LivenessMeaning.REGISTERED in set(LivenessMeaning)


@pytest.mark.parametrize(
    ("platform", "expected"),
    [("darwin", SupervisorKind.LAUNCHD), ("linux", SupervisorKind.SYSTEMD)],
)
def test_the_host_is_matched_to_its_own_supervisor(monkeypatch, platform, expected) -> None:
    """DEC-054 calls `_supervisor_for_host` the single place the platform is decided.

    Every other test in this file monkeypatches it in order to inject an adapter, so until this
    existed the function itself was covered by nothing: inverting its branch -- darwin to
    systemd -- left the whole suite green while `doctor` probed for a tool that is not
    installed. The one place a decision is made is the one place worth pinning.
    """
    from remote_agents import bootstrap
    from remote_agents.composition import onboarding

    monkeypatch.setattr(onboarding.sys, "platform", platform)

    assert bootstrap._supervisor_for_host().kind is expected


def test_a_host_that_cannot_be_described_is_a_config_error_not_a_traceback(monkeypatch) -> None:
    """The adapters refuse a home they cannot render faithfully; `serve` must survive saying so.

    `_supervisor_for_host` is reached from `serve` and the local surface, neither of which
    installs anything, so an adapter's `ValueError` would surface there as a traceback rather
    than as the handled bad-configuration path every other such answer travels.
    """
    from remote_agents import bootstrap
    from remote_agents.composition import onboarding
    from remote_agents.config import ConfigError

    def _refuses(*_args, **_kwargs):
        # The real refusal, raised the way the real adapter raises it. Driven through a stub
        # because the adapters read the host in a `default_factory` captured at import, so a
        # colon cannot be injected into `Path.home` after the fact -- and the behaviour under
        # test is the *conversion*, not which input triggers it.
        raise ValueError("supervisor home must not contain a colon: /Users/a:b")

    monkeypatch.setattr(onboarding.sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "LaunchdSupervisor", _refuses)

    with pytest.raises(ConfigError, match="cannot be described"):
        bootstrap._supervisor_for_host()


@pytest.mark.parametrize(("supervisor", "kind"), _SUPERVISORS)
def test_doctor_reports_the_platform_it_is_on_beside_the_supervisor_that_answered(
    tmp_path, monkeypatch, capsys, supervisor, kind
) -> None:
    """The report names the host, not just the tool that was asked about it.

    `service_supervisor` already says which supervisor answered. On its own that is half a
    diagnosis: it distinguishes the two adapters but says nothing about the machine, so a bug
    report reading `"service_supervisor": "launchd"` still cannot tell an Apple Silicon Mac from
    an Intel one -- and the launchd adapter's `PATH` is *derived* from `brew --prefix`, which is
    `/opt/homebrew` on the first and `/usr/local` on the second. `machine` is the field that
    makes the derived value checkable against the host it was derived on.

    Injected rather than read, so the assertion is about what `doctor` renders rather than about
    whichever machine happens to run the suite -- and so the macOS claim below can be made from
    Linux CI, which is the only place it will ever be exercised.
    """
    _arrange(tmp_path, monkeypatch, supervisor, liveness_exit_zero=True)
    monkeypatch.setattr(
        "remote_agents.bootstrap._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )
    monkeypatch.setattr(
        "remote_agents.composition.onboarding._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["platform"] == {"system": "Darwin", "release": "25.6.0", "machine": "arm64"}
    assert report["service_supervisor"] == kind.value


def test_doctor_reports_a_mac_as_a_platform_and_never_as_a_fault(
    tmp_path, monkeypatch, capsys
) -> None:
    """DEC-002's rule, applied to the platform: reported for diagnosis, never a health gate.

    The failure this forbids is cheap to write and hard to see afterwards -- a `components`
    entry keyed on the platform, or a `healthy` term that reads `system == "Linux"`, either of
    which makes a correctly installed Mac report itself broken for being a Mac. `onboard` now
    takes its exit status from a health report (DEC-058), so a platform that could move
    `healthy` would be a platform that could fail an unattended install on the supported OS the
    whole plan exists to support.

    Asserting `"platform" not in components` is the part with teeth. Asserting only
    `healthy is True` would pass just as well on a host whose every other component happened to
    be green, which is exactly the arrangement here.
    """
    launchd = LaunchdSupervisor(
        interpreter=Path("/opt/ra/bin/python3"),
        home=Path("/Users/tester"),
        uid=501,
        homebrew_prefix=lambda: None,
    )
    _arrange(tmp_path, monkeypatch, launchd, liveness_exit_zero=True)
    monkeypatch.setattr(
        "remote_agents.bootstrap._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )
    monkeypatch.setattr(
        "remote_agents.composition.onboarding._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["platform"]["system"] == "Darwin"
    assert report["healthy"] is True
    assert "platform" not in report["components"]


def test_the_reported_platform_identity_describes_this_actual_host() -> None:
    """The one test that reads the real host, because every other one injects the answer.

    Without it `_host_platform` is covered by nothing: the injected `lambda` above satisfies the
    render assertions whatever the function does, so a body returning three empty strings -- or
    reading `platform.system()` into the `machine` key -- would leave the suite green. The same
    gap `test_the_host_is_matched_to_its_own_supervisor` exists to close, one function along.

    The key set is asserted exactly rather than as a subset. This dict is a report field an
    operator and a bug report both read, so a key silently appearing or vanishing is a change
    to a published shape, not an implementation detail.
    """
    import platform as platform_module

    from remote_agents import bootstrap

    identity = bootstrap._host_platform()

    assert set(identity) == {"system", "release", "machine"}
    assert identity["system"] == platform_module.system()
    assert identity["release"] == platform_module.release()
    assert identity["machine"] == platform_module.machine()
    assert all(isinstance(value, str) and value for value in identity.values())


#: The config text `describe_schema_drift` refuses: `[limits]` is missing two keys this build
#: requires, which is the real incident `test_live_service.py` records rather than a synthetic
#: parse error. What matters here is only that the file does not load.
def _unloadable_config(directory: Path) -> Path:
    config = directory / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{directory}"\n'
        f'registry_path = "{directory / "registry.yaml"}"\n'
        f'database_path = "{directory / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n",
        encoding="utf-8",
    )
    return config


def test_doctor_reports_the_platform_even_when_the_config_will_not_load(
    tmp_path, monkeypatch, capsys
) -> None:
    """The second render path, and the one where the answer is worth most.

    `doctor` has two report shapes, not one: the full report, and this minimal one for a config
    that would not load -- which deliberately claims nothing it did not probe, because the
    registry and database paths are read *out of* the file that failed. The platform is the
    exception that belongs here, because it is the one fact still knowable when the config is
    not: it comes from the running process, never from the file.

    It is also the path a fresh Mac actually takes. `config/remote-agents.example.toml`
    hardcodes `/home/...`, so an operator who copied it onto a Mac lands exactly here -- and
    "you are on Darwin" is the sentence that explains why. Adding the field to the full report
    alone would have left this branch, on the platform this whole plan exists to support, still
    unable to say which platform it was.
    """
    config = _unloadable_config(tmp_path)
    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home", lambda _home: _DoctorPaths(config)
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )
    monkeypatch.setattr(
        "remote_agents.composition.onboarding._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )

    assert main(["doctor", "--json"]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["config"]["readable"] is False
    assert report["checked"] is False
    assert report["platform"] == {"system": "Darwin", "release": "25.6.0", "machine": "arm64"}


def test_onboarding_reports_the_platform_even_when_the_config_will_not_load(
    tmp_path, monkeypatch, capsys
) -> None:
    """The same branch, in the other function that has it -- the sibling instance.

    `_report_on_the_onboarded_host` carries its own copy of the unreadable-config early return,
    so a fix applied to the `doctor` command alone leaves onboarding's verification step still
    silent about the platform. That is this repository's recorded failure mode, not a
    hypothetical: `985a37c` is a remediation round whose whole subject was a fix that closed on
    only one of two paths.

    Onboarding is also where it matters most, because DEC-058 makes this function's return value
    an unattended installer's exit status -- so this is the report a script's operator reads
    after a failed one-line install on a machine they may not be sitting at.
    """
    config = _unloadable_config(tmp_path)
    monkeypatch.setattr(
        "remote_agents.bootstrap._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )
    monkeypatch.setattr(
        "remote_agents.composition.onboarding._host_platform",
        lambda: {"system": "Darwin", "release": "25.6.0", "machine": "arm64"},
    )

    from remote_agents.composition import onboarding

    assert (
        onboarding._report_on_the_onboarded_host(_DoctorPaths(config), installed_daemon=False) == 1
    )

    report = json.loads(capsys.readouterr().out)
    assert report["config"]["readable"] is False
    assert report["checked"] is False
    assert report["platform"] == {"system": "Darwin", "release": "25.6.0", "machine": "arm64"}


_SYSTEMD = SystemdSupervisor(interpreter=Path("/opt/ra/bin/python3"), home=Path("/home/tester"))

_HOP_INSTALLED = "status-line hop installed"
_HOP_NOT_INSTALLED = (
    "status-line hop not installed (run remote-agents install-agent-hooks --provider claude)"
)


@pytest.mark.parametrize(
    ("arrangement", "expected"),
    [
        pytest.param("installed", _HOP_INSTALLED, id="installed"),
        pytest.param("unwrapped", _HOP_NOT_INSTALLED, id="not-installed"),
        pytest.param("absent", _HOP_NOT_INSTALLED, id="no-settings-file"),
    ],
)
def test_doctor_reports_the_status_line_hop_and_never_moves_healthy_on_it(
    tmp_path, monkeypatch, capsys, arrangement, expected
) -> None:
    """Where the Claude figure comes from is reported; an absent hop is not ill health.

    DEC-056's rule for an optional agent CLI, applied to an optional hop: a host that never
    ran `install-agent-hooks --provider claude` has a limits pane saying "no reading yet" for
    Claude, which is a fact worth naming in the one command an operator already runs, and
    not a fault worth failing an otherwise healthy deploy over. Read through the installer's
    own recogniser, so `doctor` and `--remove` cannot disagree about what "installed" means.
    """
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    settings = default_settings_path(tmp_path, provider="claude")
    if arrangement != "absent":
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            json.dumps({"statusLine": {"type": "command", "command": "statusline.sh"}}) + "\n",
            encoding="utf-8",
        )
    if arrangement == "installed":
        install_agent_hooks(settings)

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["claude_limits"] == expected
    assert report["healthy"] is True
    assert "claude_limits" not in report["components"]


_SOURCE_STATUS_LINE = "status line"
_SOURCE_USAGE_API = "usage API (reads ~/.claude/.credentials.json and calls api.anthropic.com)"


@pytest.mark.parametrize(
    ("stated", "expected"),
    [
        pytest.param(None, _SOURCE_STATUS_LINE, id="default"),
        pytest.param("status-line", _SOURCE_STATUS_LINE, id="status-line"),
        pytest.param("usage-api", _SOURCE_USAGE_API, id="usage-api"),
    ],
)
def test_doctor_names_the_claude_limits_source_and_what_it_costs(
    tmp_path, monkeypatch, capsys, stated, expected
) -> None:
    """The switch is a trust-boundary decision, so the report says which side it is on.

    The `usage API` sentence names the credential file it reads and the host it calls in the
    plan's own words: an operator reading `doctor` learns the cost of the setting from the
    same line that reports it. Neither reading moves `healthy` (DEC-056's rule).
    """
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    if stated is not None:
        config = tmp_path / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8") + f'claude_limits_source = "{stated}"\n',
            encoding="utf-8",
        )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["claude_limits_source"] == expected
    assert report["healthy"] is True
    assert "claude_limits_source" not in report["components"]


@pytest.mark.parametrize(
    ("stated", "expected"),
    [
        pytest.param(None, "off", id="default"),
        pytest.param("off", "off", id="off"),
        pytest.param(
            "usage-api",
            "usage API (reads ~/.config/cursor/auth.json and calls api2.cursor.sh; once that login "
            "is unusable and cursor-agent runs Grok, runs `cursor-agent usage --json` instead)",
            id="usage-api",
        ),
    ],
)
def test_doctor_names_the_cursor_limits_source_and_what_it_costs(
    tmp_path, monkeypatch, capsys, stated, expected
) -> None:
    """Cursor's switch is the same trust-boundary decision, so the report says its side too.

    Claude's line is unmoved by it: the two switches share a literal and nothing else."""
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    if stated is not None:
        config = tmp_path / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8") + f'cursor_limits_source = "{stated}"\n',
            encoding="utf-8",
        )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["cursor_limits_source"] == expected
    assert report["claude_limits_source"] == _SOURCE_STATUS_LINE
    assert report["healthy"] is True
    assert "cursor_limits_source" not in report["components"]


@pytest.mark.parametrize(
    ("stated", "expected"),
    [
        pytest.param(None, "off", id="default"),
        pytest.param("off", "off", id="off"),
        pytest.param(
            "usage-api",
            "usage API (asks the running shared OpenCode service's read-only limits route for "
            "OpenCode Go allowance and Console budgets; that service uses its existing Console "
            "workspace login and contacts opencode.ai)",
            id="usage-api",
        ),
    ],
)
def test_doctor_names_the_opencode_limits_source_and_what_it_costs(
    tmp_path, monkeypatch, capsys, stated, expected
) -> None:
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    if stated is not None:
        config = tmp_path / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8") + f'opencode_limits_source = "{stated}"\n',
            encoding="utf-8",
        )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["opencode_limits_source"] == expected
    assert report["cursor_limits_source"] == "off"
    assert report["healthy"] is True
    assert "opencode_limits_source" not in report["components"]


@pytest.mark.parametrize("malformed, expected", [(False, "missing"), (True, "unusable")])
def test_doctor_reports_the_grok_hook_independently_of_delivery(
    tmp_path, monkeypatch, capsys, malformed, expected
):
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    path = default_settings_path(tmp_path, provider="grok")
    if malformed:
        path.parent.mkdir(parents=True)
        path.write_text("broken json")
    assert main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["grok_hook"] == expected


def test_doctor_prints_each_remote_control_beside_the_verdict(
    tmp_path, monkeypatch, capsys
) -> None:
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    assert main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["remote_control"] == {"example": "off"}
    assert report["healthy"] is True and "remote_control" not in report["components"]


def test_doctor_prints_a_hooks_line_for_every_agent_beside_the_verdict(
    tmp_path, monkeypatch, capsys
) -> None:
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    assert main(["doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report["hooks"]) == {"claude", "codex", "cursor-agent", "opencode", "pi", "agy"}
    assert report["hooks"]["codex"].startswith("missing (run remote-agents install-agent-hooks")
    assert report["healthy"] is True and "hooks" not in report["components"]


@pytest.mark.parametrize(
    ("stated", "expected"),
    [(None, "off"), ("off", "off"), ("on", "on (calls provider.invalid)"), ("later", "off")],
)
def test_doctor_reports_each_provider_account_with_what_its_value_reads_and_calls(
    tmp_path, monkeypatch, capsys, stated, expected
) -> None:
    """Off the accounts' registry, so a new account costs no edit here (DEC-200)."""
    from remote_agents.adapters.accounts import registry
    from remote_agents.ports.limit_account import AccountDescriptor, AccountId, RowLayout
    from remote_agents.ports.provider_descriptor import LimitsSourceSpec

    words = {"off": "off", "on": "on (calls provider.invalid)"}
    switch = LimitsSourceSpec(
        title="Stand In limits",
        row="Stand In",
        labels=words,
        short={"off": "off", "on": "on"},
        cycle=("off", "on"),
        config_key="stand-in",
        default="off",
        report=words,
    )
    account = AccountDescriptor(
        AccountId("stand-in"), "Stand In", RowLayout.WINDOWS, switch, ("x",), lambda _sources: None
    )
    monkeypatch.setattr(registry, "account_descriptors", lambda: (account,))
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    if stated is not None:
        config = tmp_path / "config.toml"
        config.write_text(f'{config.read_text()}\n[limit_accounts]\nstand-in = "{stated}"\n')

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["limit_accounts.stand-in"] == f"{expected} · no key found"
    assert report["claude_limits_source"] == _SOURCE_STATUS_LINE
    assert report["healthy"] is True


def test_doctor_reports_a_switch_a_fourth_vertical_declares_with_no_edit_to_doctor(
    tmp_path, monkeypatch, capsys
) -> None:
    """The report is built from the declared specs, not from a fixed list of names (BL-164).

    Codex is given a spec it does not have; its line appears under that spec's key, in that
    spec's words for the value the file states -- here nothing, so the default."""
    import dataclasses

    from remote_agents.adapters.agents import registry
    from remote_agents.ports.provider_descriptor import LimitsSourceSpec

    fourth = LimitsSourceSpec(
        title="Fourth limits",
        row="Fourth",
        labels={"off": "Off", "on": "On"},
        short={"off": "off", "on": "on"},
        cycle=("off", "on"),
        config_key="fourth_limits_source",
        default="off",
        report={"off": "off (the fourth vertical's words)", "on": "on"},
    )
    declared = registry.provider_descriptors

    def with_a_fourth(**kwargs):
        return tuple(
            dataclasses.replace(d, limits_source=fourth) if str(d.profile_id) == "codex" else d
            for d in declared(**kwargs)
        )

    monkeypatch.setattr(registry, "provider_descriptors", with_a_fourth)
    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["fourth_limits_source"] == "off (the fourth vertical's words)"
    assert report["claude_limits_source"] == _SOURCE_STATUS_LINE
    assert report["cursor_limits_source"] == "off"
    assert report["opencode_limits_source"] == "off"


async def _use(database: Path, *, sessions=(), schedules=(), rollovers=()) -> None:
    """A store at this build's schema, holding what the service would have written there."""
    from datetime import UTC, datetime

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
    from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.domain.models import (
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
    )
    from remote_agents.ports.schedules import Once, Schedule

    at = datetime(2027, 1, 1, tzinfo=UTC)
    connection = open_database(database, migrations=MIGRATIONS)
    try:
        for number, (agent, state) in enumerate(sessions, 1):
            await SQLiteSessionStore(connection).save(
                SessionRecord(
                    SessionId.new(),
                    ProjectId("p"),
                    ProfileId(agent),
                    SessionDisplayIdentity("p", agent, "regular", number),
                    state,
                    at,
                )
            )
        for number, (agent, paused) in enumerate(schedules):
            await SQLiteScheduleStore(connection).add(
                Schedule(
                    id=f"s{number}",
                    project_id=ProjectId("p"),
                    profile_id=ProfileId(agent),
                    prompt="go",
                    when=Once(datetime(2027, 2, 1)),
                    paused=paused,
                    next_fire_at=None if paused else at,
                    created_at=at,
                )
            )
        for number, agent in enumerate(rollovers):
            assert await SQLiteRolloverStore(connection).open_for_ready(
                SessionId.new(),
                f"h-{number:020x}",
                project_id=ProjectId("p"),
                profile_id=ProfileId(agent),
                plan=None,
                at=at,
            )
    finally:
        connection.close()


def _without(monkeypatch, *missing: str) -> None:
    monkeypatch.setattr(
        "remote_agents.bootstrap.probe_profiles",
        lambda *_a, **_k: tuple(
            ProfileCompatibility(ProfileId(name), False, None, "BLOCKED", "executable_missing")
            if name in missing
            else _compatibility(name)
            for name in AGENT_IDS
        ),
    )


@pytest.mark.parametrize(
    ("rows", "use"),
    [
        ({"sessions": [("opencode", "running"), ("opencode", "untrusted")]}, "2 live sessions"),
        ({"schedules": [("opencode", False)]}, "1 schedule"),
        ({"rollovers": ["opencode"]}, "a rollover under way"),
    ],
)
def test_doctor_names_a_missing_agent_the_store_says_is_in_use(
    tmp_path, monkeypatch, capsys, rows, use
) -> None:
    from remote_agents.domain.models import SessionState

    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    monkeypatch.setattr("remote_agents.bootstrap._service_search_path", lambda _supervisor: None)
    _without(monkeypatch, "opencode")
    if "sessions" in rows:
        rows = {"sessions": [(agent, SessionState(state)) for agent, state in rows["sessions"]]}
    asyncio.run(_use(tmp_path / "sessions.sqlite3", **rows))

    # The exit status still says that the report could be made, never that the host is well.
    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is False
    assert report["missing_agents"] == {"opencode": f"cannot be found, and is in use: {use}"}


def test_doctor_does_not_count_an_agent_whose_work_is_over(tmp_path, monkeypatch, capsys) -> None:
    from remote_agents.domain.models import SessionState

    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    monkeypatch.setattr("remote_agents.bootstrap._service_search_path", lambda _supervisor: None)
    _without(monkeypatch, "opencode")
    config = tmp_path / "config.toml"
    config.write_text(f"{config.read_text()}\n[rollover]\nauto_rollover = true\n")
    asyncio.run(
        _use(
            tmp_path / "sessions.sqlite3",
            sessions=[("opencode", SessionState.ENDED), ("claude", SessionState.RUNNING)],
            schedules=[("opencode", True)],
        )
    )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is True
    assert "missing_agents" not in report


def test_doctor_looks_where_the_service_looks(tmp_path, monkeypatch, capsys) -> None:
    """December 2026: this shell found OpenCode, the service did not, and all read healthy."""
    from remote_agents.domain.models import SessionState

    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    shell, service = tmp_path / "shell", tmp_path / "service"
    for folder, names in ((shell, ("claude", "opencode")), (service, ("claude",))):
        folder.mkdir()
        for name in names:
            (folder / name).write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / name).chmod(0o700)
    monkeypatch.setenv("PATH", f"{shell}:/usr/bin:/bin")
    monkeypatch.setattr(
        "remote_agents.bootstrap._service_search_path", lambda _supervisor: str(service)
    )
    asyncio.run(
        _use(
            tmp_path / "sessions.sqlite3",
            sessions=[("opencode", SessionState.RUNNING), ("claude", SessionState.RUNNING)],
        )
    )

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is False
    assert report["missing_agents"] == {
        "opencode": "cannot be found by the service, only from this shell, and is in use:"
        " 1 live session"
    }


def test_doctor_from_a_shell_with_a_shorter_path_names_nothing_the_service_finds(
    tmp_path, monkeypatch, capsys
) -> None:
    from remote_agents.domain.models import SessionState

    _arrange(tmp_path, monkeypatch, _SYSTEMD, liveness_exit_zero=True)
    _without(monkeypatch, "opencode")
    service = tmp_path / "service"
    service.mkdir()
    (service / "opencode").write_text("#!/bin/sh\n", encoding="utf-8")
    (service / "opencode").chmod(0o700)
    monkeypatch.setattr(
        "remote_agents.bootstrap._service_search_path", lambda _supervisor: str(service)
    )
    asyncio.run(_use(tmp_path / "sessions.sqlite3", sessions=[("opencode", SessionState.RUNNING)]))

    assert main(["doctor", "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is True
    assert "missing_agents" not in report


def test_the_services_path_is_read_from_the_running_service(tmp_path, monkeypatch) -> None:
    from remote_agents import bootstrap

    (tmp_path / "77").mkdir()
    (tmp_path / "77" / "environ").write_bytes(b"HOME=/h\0PATH=/a:/b\0TOKEN=secret\0")
    answers = iter((77, 78, None))
    monkeypatch.setattr(bootstrap, "_service_pid", lambda _supervisor: next(answers))

    assert bootstrap._service_search_path(_SYSTEMD, proc=tmp_path) == "/a:/b"
    assert bootstrap._service_search_path(_SYSTEMD, proc=tmp_path) is None
    assert bootstrap._service_search_path(_SYSTEMD, proc=tmp_path) is None


def test_the_services_path_on_a_mac_is_the_one_its_agent_file_carries() -> None:
    from remote_agents import bootstrap

    path = bootstrap._service_search_path(_SUPERVISORS[1].values[0])
    assert path is not None and path.split(":")[0] == "/Users/tester/.local/bin"
