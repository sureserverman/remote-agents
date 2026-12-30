"""The `upgrade` verb the pinned install took away, and the release line `doctor` gained."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from remote_agents.bootstrap import DEFAULT_REPOSITORY, main
from remote_agents.composition import onboarding


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Record every command the upgrade would run, and run none of them."""
    recorded: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        onboarding, "_run_command", lambda argv, **_: recorded.append(tuple(argv)) or 0
    )
    monkeypatch.setattr(onboarding, "_installed_executable", lambda: "/opt/bin/remote-agents")
    return recorded


def _offering(monkeypatch: pytest.MonkeyPatch, *tags: str) -> None:
    monkeypatch.setattr(onboarding, "_remote_release_tags", lambda *_a, **_k: tags)


def test_the_install_script_and_the_upgrade_command_name_the_same_repository() -> None:
    """`scripts/install.sh` is not packaged into the wheel, so an installed copy cannot read it.

    The two therefore hold the default separately and nothing but this makes them agree -- which
    matters, because an upgrade that silently pointed somewhere else would be installing code
    from a source the operator never chose.
    """
    script = Path(__file__).resolve().parents[2] / "scripts" / "install.sh"

    assert f"REMOTE_AGENTS_REPOSITORY:={DEFAULT_REPOSITORY}" in script.read_text(encoding="utf-8")


def test_an_upgrade_installs_the_newest_tag_and_then_re_registers_the_daemon(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    """Both halves, in that order. Installing without re-registering leaves the unit naming the
    old executable, which is the case `scripts/install.sh` ends with onboarding for."""
    monkeypatch.setattr(onboarding, "__version__", "0.23.0")
    _offering(monkeypatch, "v0.23.0", "v0.24.0", "main")

    assert main(["upgrade"]) == 0

    assert ran == [
        (
            "uv",
            "tool",
            "install",
            "--managed-python",
            "--force",
            f"remote-agents @ git+{DEFAULT_REPOSITORY}@v0.24.0",
        ),
        ("/opt/bin/remote-agents", "onboard", "--install-daemon"),
    ]


def test_an_install_that_failed_does_not_touch_the_daemon(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A unit re-registered against a failed install would name an executable that is not there."""
    monkeypatch.setattr(onboarding, "__version__", "0.23.0")
    _offering(monkeypatch, "v0.24.0")
    attempted: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        onboarding,
        "_run_command",
        lambda argv, **_: attempted.append(tuple(argv)) or (1 if argv[0] == "uv" else 0),
    )

    assert main(["upgrade"]) == 1

    assert [argv[0] for argv in attempted] == ["uv"], "the daemon was re-registered anyway"


def test_an_up_to_date_install_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(onboarding, "__version__", "0.24.0")
    _offering(monkeypatch, "v0.24.0")

    assert main(["upgrade"]) == 0

    assert ran == []
    assert "already up to date" in capsys.readouterr().out


def test_check_reports_an_available_upgrade_without_taking_it(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    """What makes this safe to run from a habit, or from a cron line."""
    monkeypatch.setattr(onboarding, "__version__", "0.23.0")
    _offering(monkeypatch, "v0.24.0")

    assert main(["upgrade", "--check"]) == 0

    assert ran == []
    assert "an upgrade is available" in capsys.readouterr().out


def test_a_target_that_is_not_a_pinned_tag_is_refused(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    """`scripts/install.sh`'s rule, kept rather than re-derived: a branch moves, and what you
    install today would not be what you install tomorrow."""
    assert main(["upgrade", "--version", "main"]) == 2

    assert ran == []
    assert "not a release tag" in capsys.readouterr().err


def test_a_remote_that_cannot_be_read_fails_loudly_rather_than_installing_something(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    _offering(monkeypatch)

    assert main(["upgrade"]) == 1

    assert ran == []
    assert "--version" in capsys.readouterr().err


def test_an_explicit_older_version_is_installed_rather_than_refused(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]]
) -> None:
    """Naming a tag is a deliberate act, including to roll back off a bad release."""
    monkeypatch.setattr(onboarding, "__version__", "0.81.0")

    assert main(["upgrade", "--version", "v0.80.0"]) == 0

    assert ran[0][-1].endswith("@v0.80.0")


def test_an_explicit_version_older_than_the_floor_is_refused(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    """DEC-185: installing below 0.80.0 gives a store this tool cannot open."""
    assert main(["upgrade", "--version", "v0.79.9"]) == 2

    assert ran == []
    assert "v0.80.0" in capsys.readouterr().err


def test_a_check_against_an_older_version_is_refused_the_same_way(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    assert main(["upgrade", "--check", "--version", "v0.79.9"]) == 2

    assert ran == []
    assert "v0.80.0" in capsys.readouterr().err


def test_the_release_check_is_bounded_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """`doctor` runs at the end of every onboard, including on hosts with no route out."""
    monkeypatch.setattr(onboarding.shutil, "which", lambda _name: None)

    assert onboarding._remote_release_tags(DEFAULT_REPOSITORY) == ()

    state = onboarding._release_state(DEFAULT_REPOSITORY)
    assert state["latest"] is None
    assert state["newer_available"] is False
    assert state["reason"] == "release_list_unavailable"


def _remote_carrying(path: Path, *tags: str) -> str:
    """A real git repository with these tags, to be asked by the real `git ls-remote`."""
    settings = ("user.name=t", "user.email=t@example.invalid", "core.hooksPath=/dev/null")
    git = ("git", "-C", str(path), *(part for one in settings for part in ("-c", one)))
    subprocess.run(("git", "init", "-q", str(path)), check=True)
    subprocess.run((*git, "commit", "-q", "--allow-empty", "-m", "first"), check=True)
    for tag in tags:
        subprocess.run((*git, "tag", "-a", "-m", tag, tag), check=True)
    return str(path)


def test_a_tag_of_the_planning_plugin_is_never_offered_as_a_release(tmp_path: Path) -> None:
    """The plugin's old tags share this remote; none may be read as a service release."""
    remote = _remote_carrying(tmp_path, "v0.111.0", "planning--v6.2.0", "planning/v6.3.0")

    tags = onboarding._remote_release_tags(remote, timeout=15)

    assert "planning/v6.3.0" in tags
    assert onboarding.newest_release(tags) == "v0.111.0"


def test_the_first_joint_release_is_offered_over_the_last_separate_one(tmp_path: Path) -> None:
    remote = _remote_carrying(tmp_path, "v0.111.0", "planning--v6.2.0", "v7.0.0")

    tags = onboarding._remote_release_tags(remote, timeout=15)

    assert onboarding.newest_release(tags) == "v7.0.0"


def test_an_upgrade_says_the_daemon_is_restarted_and_not_that_it_picks_up_the_new_code(
    monkeypatch: pytest.MonkeyPatch, ran: list[tuple[str, ...]], capsys: pytest.CaptureFixture
) -> None:
    """BL-104: "so it picks up the new code" was printed over a re-registration that did nothing.

    Re-onboarding now restarts a running service and reports the outcome itself; `upgrade` says
    what it is about to do, and claims nothing about the result.
    """
    monkeypatch.setattr(onboarding, "__version__", "0.23.0")
    _offering(monkeypatch, "v0.23.0", "v0.24.0")

    assert main(["upgrade"]) == 0

    out = capsys.readouterr().out
    assert "picks up the new code" not in out
    assert "restart" in out


def test_an_upgrade_whose_restart_could_not_be_verified_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Re-onboarding exits 1 when it cannot prove the new process; the upgrade passes that on."""
    monkeypatch.setattr(
        onboarding, "_run_command", lambda argv, **_: 1 if "--install-daemon" in argv else 0
    )
    monkeypatch.setattr(onboarding, "_installed_executable", lambda: "/opt/bin/remote-agents")
    monkeypatch.setattr(onboarding, "__version__", "0.23.0")
    _offering(monkeypatch, "v0.23.0", "v0.24.0")

    assert main(["upgrade"]) != 0


def test_the_onboard_child_is_not_cut_off_by_a_bound_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`upgrade` runs `onboard --install-daemon`, which bounds every command it runs itself. Under a
    bound of the parent's, a slow chain of them -- a dependency install, five supervisor verbs,
    eight liveness waits -- could be killed before it reported whether the restart was proved."""
    bounds: dict[str, int | None] = {}

    def run(argv, timeout=onboarding._COMMAND_SECONDS):
        bounds["onboard" if "--install-daemon" in argv else argv[0]] = timeout
        return 0

    monkeypatch.setattr(onboarding, "_run_command", run)
    monkeypatch.setattr(onboarding, "_installed_executable", lambda: "/opt/bin/remote-agents")
    monkeypatch.setattr(onboarding, "__version__", "0.48.0")
    _offering(monkeypatch, "v0.48.0", "v0.48.1")

    assert main(["upgrade"]) == 0

    assert bounds["onboard"] is None, bounds
    assert bounds["uv"] == onboarding._COMMAND_SECONDS, "the install itself stays bounded"
