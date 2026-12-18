"""OpenCode pairing: verified readings, bounded provider calls and reversible operations.

The runner and probes are faked, so these assert this adapter's decisions rather than a real
service: independent configuration/availability/route readings, identity verification,
allowlisted environment and bounded output, a disabled configuration never overridden by
Start, stale transitions refused after re-read, cross-process mutation serialization,
fresh explicit confirmation for every remote exposure, and distinct route-disablement versus
client-revocation versus process-stop semantics.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.agents.opencode import pairing as pairing_module
from remote_agents.adapters.agents.opencode.pairing import (
    MAXIMUM_OUTPUT_CHARACTERS,
    MAXIMUM_SETTINGS_BYTES,
    OpenCodePairing,
)
from remote_agents.ports.host_pairing import (
    HostPairingCleanupError,
    HostPairingLockError,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
)

_LINK = "http://127.0.0.1:49374/auth/connect/token-redacted"
_URL = "http://127.0.0.1:49374"


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    settings = tmp_path / ".config" / "opencode" / "service.json"
    state = tmp_path / ".local" / "state" / "opencode" / "service.json"
    settings.parent.mkdir(parents=True)
    state.parent.mkdir(parents=True)
    return settings, state


def _write(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document), encoding="utf-8")


def _state_document(**overrides: Any) -> dict[str, Any]:
    document = {
        "id": "service-identity-1",
        "version": "2.5.1",
        "url": _URL,
        "pid": 4242,
        "password": "state-secret-not-for-output",
    }
    document.update(overrides)
    return document


class Runner:
    """A scripted provider runner plus identity/listener probes recording every call."""

    def __init__(
        self,
        *,
        probe: bool = True,
        listening: bool = False,
        handler: Any = None,
    ) -> None:
        self.handler = handler
        self.probe_result = probe
        self.probe_answer: Any = None
        self.listening_result = listening
        self.calls: list[tuple[str, ...]] = []
        self.environments: list[dict[str, str]] = []
        self.probe_calls: list[tuple[str, int, str]] = []
        self.listener_calls: list[tuple[str, int]] = []
        self.gate: asyncio.Event | None = None
        self.concurrent = 0
        self.max_concurrent = 0

    async def __call__(self, argv: tuple[str, ...], environment: Any) -> tuple[int, str]:
        self.calls.append(argv)
        self.environments.append(dict(environment))
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.handler is not None:
                return self.handler(argv, environment)
            return 1, ""
        finally:
            self.concurrent -= 1

    async def probe(self, url: str, password: str, pid: int, version: str) -> bool:
        self.probe_calls.append((url, pid, version))
        if self.probe_answer is not None:
            return bool(self.probe_answer(url, password, pid, version))
        return self.probe_result

    async def listener(self, host: str, port: int) -> bool:
        self.listener_calls.append((host, port))
        return self.listening_result


def _pairing(
    settings: Path,
    state: Path,
    runner: Runner,
    *,
    cleanup_check: Any = None,
    environment: dict[str, str] | None = None,
) -> OpenCodePairing:
    return OpenCodePairing(
        Path("/tools/opencode"),
        settings,
        state_path=state,
        run=runner,
        probe=runner.probe,
        listener=runner.listener,
        cleanup_check=cleanup_check,
        environment=environment,
    )


def _serving_handler(
    settings: Path,
    state: Path,
    *,
    remote_route: bool = False,
    password: str = "old-password",
) -> Any:
    def handle(argv: tuple[str, ...], _environment: Any) -> tuple[int, str]:
        del _environment
        command = argv[1:]
        if command == ("service", "status"):
            return 0, f"{_URL}\n"
        if command == ("service", "start") or command == ("service", "stop"):
            return 0, ""
        if command == ("pair",):
            return 0, f"  {_LINK}\n"
        if command == ("pair", "--remote", "--yes"):
            config = json.loads(settings.read_text())
            config["remote"] = {"route": "route-new"}
            _write(settings, config)
            return 0, f"  {_LINK}\n"
        if command == ("service", "set", "remote", "false"):
            config = json.loads(settings.read_text())
            config.pop("remote", None)
            _write(settings, config)
            return 0, ""
        if command == ("service", "unset", "password"):
            config = json.loads(settings.read_text())
            config.pop("password", None)
            _write(settings, config)
            return 0, ""
        if command == ("service", "restart"):
            config = json.loads(settings.read_text())
            if "password" not in config:
                config["password"] = "new-password"
                _write(settings, config)
            _write(state, _state_document(password=config["password"]))
            return 0, f"{_URL}\n"
        return 1, ""

    return handle


# ------------------------------------------------------------------------------- readings


async def test_reads_identity_configuration_availability_and_route_independently(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(
        settings,
        {"disabled": False, "remote": {"route": "route-abc"}},
    )
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    reading = await pairing.reading()

    assert reading.state is PairingState.SERVING
    assert reading.configured is ServiceConfiguration.ENABLED
    assert reading.availability is ServiceAvailability.SERVING
    assert reading.route is RemoteRouteState.CONFIGURED
    assert reading.remote_route is True
    assert reading.identity_verified is True
    assert reading.identity is not None
    assert reading.identity.service_id == "service-identity-1"
    assert reading.identity.pid == 4242
    assert reading.identity.version == "2.5.1"
    assert runner.probe_calls == [(_URL, 4242, "2.5.1")]


async def test_a_stopped_service_is_stopped_when_nothing_listens(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    runner = Runner(handler=lambda argv, env: (0, "stopped\n"))
    pairing = _pairing(settings, state, runner)

    reading = await pairing.reading()

    assert reading.state is PairingState.STOPPED
    assert reading.configured is ServiceConfiguration.ENABLED
    assert reading.availability is ServiceAvailability.STOPPED
    assert reading.route is RemoteRouteState.NONE
    assert reading.identity_verified is False


async def test_disabled_configuration_outranks_status_but_other_facts_stay_independent(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": True, "remote": {"route": "route-abc"}})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    reading = await pairing.reading()

    assert reading.state is PairingState.DISABLED
    assert reading.configured is ServiceConfiguration.DISABLED
    assert reading.availability is ServiceAvailability.SERVING
    assert reading.identity_verified is True
    assert reading.route is RemoteRouteState.CONFIGURED


@pytest.mark.parametrize(
    "remote",
    [
        {},
        {"route": ""},
        {"route": 12},
        {"url": "https://example.invalid"},
        "route-abc",
        [],
    ],
)
async def test_a_remote_object_alone_proves_no_route(
    layout: tuple[Path, Path], remote: Any
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False, "remote": remote})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    reading = await pairing.reading()

    assert reading.route is RemoteRouteState.BROKEN
    assert reading.remote_route is False
    assert reading.state is PairingState.BROKEN_ROUTE


async def test_absent_malformed_foreign_and_unreadable_are_distinct(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})

    absent = Runner(handler=lambda argv, env: (127, ""))
    assert (
        await _pairing(settings, state, absent).reading()
    ).availability is ServiceAvailability.ABSENT
    assert (await _pairing(settings, state, absent).reading()).state is PairingState.ABSENT

    failure = Runner(handler=lambda argv, env: (1, "boom"))
    reading = await _pairing(settings, state, failure).reading()
    assert reading.availability is ServiceAvailability.UNREADABLE
    assert reading.state is PairingState.UNREADABLE

    stopped_but_listening = Runner(handler=lambda argv, env: (0, "stopped\n"), listening=True)
    reading = await _pairing(settings, state, stopped_but_listening).reading()
    assert reading.availability is ServiceAvailability.FOREIGN_LISTENER
    assert reading.state is PairingState.FOREIGN_LISTENER

    # OpenCode says "stopped" when it cannot read its own state, while its service still
    # listens (measured on 2.5.1). Whose listener that is cannot be told, so it is unreadable.
    for broken in ("{not json", None):
        if broken is None:
            _write(state, _state_document())
            state.chmod(0)
        else:
            state.write_text(broken, encoding="utf-8")
        reading = await _pairing(settings, state, stopped_but_listening).reading()
        assert reading.availability is ServiceAvailability.UNREADABLE
        assert reading.state is PairingState.UNREADABLE
        state.chmod(0o600)
        state.unlink()

    _write(settings, {"disabled": False})
    _write(state, _state_document())
    identity_mismatch = Runner(
        handler=_serving_handler(settings, state), probe=False, listening=True
    )
    reading = await _pairing(settings, state, identity_mismatch).reading()
    assert reading.availability is ServiceAvailability.FOREIGN_LISTENER
    assert reading.identity_verified is False

    settings.write_text("{not json", encoding="utf-8")
    status_ok = Runner(handler=lambda argv, env: (0, "stopped\n"))
    reading = await _pairing(settings, state, status_ok).reading()
    assert reading.configured is ServiceConfiguration.UNREADABLE
    assert reading.route is RemoteRouteState.UNREADABLE
    assert reading.availability is ServiceAvailability.STOPPED
    assert reading.state is PairingState.UNREADABLE


async def test_a_malformed_service_identity_is_unreadable(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    state.write_text('{"id": 5}', encoding="utf-8")
    runner = Runner(handler=lambda argv, env: (0, f"{_URL}\n"))

    reading = await _pairing(settings, state, runner).reading()

    assert reading.availability is ServiceAvailability.UNREADABLE
    assert reading.identity_verified is False
    assert reading.state is PairingState.UNREADABLE


# ----------------------------------------------------------- environment and output limits


async def test_child_environment_is_allowlisted_and_output_is_bounded(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(
        settings,
        state,
        runner,
        environment={
            "PATH": "/bin",
            "HTTPS_PROXY": "http://proxy.invalid:8080",
            "SECRET_TOKEN": "never-pass-me",
            "REMOTE_AGENTS_SESSION_ID": "session-1",
        },
    )

    await pairing.reading()

    passed = runner.environments[-1]
    assert "SECRET_TOKEN" not in passed
    assert "REMOTE_AGENTS_SESSION_ID" not in passed
    assert passed["PATH"] == "/bin"
    assert passed["HTTPS_PROXY"] == "http://proxy.invalid:8080"
    assert passed["HOME"] == str(settings.parents[2])
    assert passed["XDG_CONFIG_HOME"] == str(settings.parents[1])
    assert passed["XDG_STATE_HOME"] == str(state.parents[1])

    # A composed environment is authoritative for the allowlisted entries it omits.
    composed = Runner(handler=_serving_handler(settings, state))
    await _pairing(settings, state, composed, environment={"PATH": "/bin"}).reading()
    assert "HTTPS_PROXY" not in composed.environments[-1]
    assert "SECRET_TOKEN" not in composed.environments[-1]

    def oversized(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, f"{_URL}\n"
        return 0, "x" * (MAXIMUM_OUTPUT_CHARACTERS + 10) + _LINK

    bounded = Runner(handler=oversized)
    bound_pairing = _pairing(settings, state, bounded)
    assert await bound_pairing.pair(remote=False) is None


async def test_the_link_is_taken_by_its_route_never_repr_logged_or_stored(
    layout: tuple[Path, Path], caplog: pytest.LogCaptureFixture
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())

    def handler(argv: tuple[str, ...], env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, f"{_URL}\n"
        if argv[1:] == ("pair",):
            return 0, f"Upgrade https://example.invalid/x\n\n  {_LINK}\n"
        return 0, ""

    runner = Runner(handler=handler)
    pairing = _pairing(settings, state, runner)
    with caplog.at_level(logging.DEBUG):
        link = await pairing.pair(remote=False)
    assert link is not None and link.url == _LINK
    assert _LINK not in repr(link)
    assert _LINK not in str(link)
    for record in caplog.records:
        assert _LINK not in record.getMessage()
        assert _LINK not in str(record.args or "")
        assert str(_state_document()["password"]) not in record.getMessage()
        assert str(_state_document()["password"]) not in str(record.args or "")

    def no_link(argv: tuple[str, ...], env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, f"{_URL}\n"
        return 0, "http://127.0.0.1:49374/other\n"

    assert await _pairing(settings, state, Runner(handler=no_link)).pair(remote=False) is None


# ------------------------------------------------------------------------ mutations


async def test_enable_refuses_disabled_or_unreadable_configuration_without_provider_call(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": True})
    runner = Runner(handler=_serving_handler(settings, state))
    assert await _pairing(settings, state, runner).enable() is False
    assert runner.calls == []

    settings.write_text("{broken", encoding="utf-8")
    runner = Runner(handler=_serving_handler(settings, state))
    assert await _pairing(settings, state, runner).enable() is False
    assert runner.calls == []


async def test_enable_reads_back_a_verified_service_and_refuses_false_success(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    status = {"started": False}

    def handler(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        command = argv[1:]
        if command == ("service", "status"):
            if status["started"]:
                return 0, f"{_URL}\n"
            return 0, "stopped\n"
        if command == ("service", "start"):
            status["started"] = True
            _write(state, _state_document())
            return 0, ""
        return 1, ""

    runner = Runner(handler=handler)
    pairing = _pairing(settings, state, runner)
    assert await pairing.enable() is True
    assert [call[1:] for call in runner.calls] == [
        ("service", "status"),
        ("service", "start"),
        ("service", "status"),
    ]

    # A start command that exits zero but leaves no verified service is not success.
    settings2, state2 = layout
    _write(settings2, {})
    stale = Runner(handler=lambda argv, env: (0, "stopped\n"))
    assert await _pairing(settings2, state2, stale).enable() is False

    # Already serving is idempotent and runs no second start.
    _write(settings, {})
    _write(state, _state_document())
    serving = Runner(handler=lambda argv, env: (0, f"{_URL}\n"))
    assert await _pairing(settings, state, serving).enable() is True
    assert [call[1:] for call in serving.calls] == [("service", "status")]

    # A foreign listener is never treated as permission to start over it.
    _write(settings, {})
    foreign = Runner(handler=lambda argv, env: (0, "stopped\n"), listening=True)
    assert await _pairing(settings, state, foreign).enable() is False
    assert all(call[1:2] != ("service", "start") for call in foreign.calls)


async def test_disable_verifies_the_readback_and_malformed_config_refuses(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": True})
    _write(state, _state_document())
    running = {"running": True}

    def handler(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        command = argv[1:]
        if command == ("service", "status"):
            return (0, f"{_URL}\n") if running["running"] else (0, "stopped\n")
        if command == ("service", "stop"):
            running["running"] = False
            return 0, ""
        return 1, ""

    runner = Runner(handler=handler)
    pairing = _pairing(settings, state, runner)
    assert await pairing.disable() is True
    assert [call[1:] for call in runner.calls] == [
        ("service", "status"),
        ("service", "stop"),
        ("service", "status"),
    ]

    running["running"] = True

    # stop claims success but the service stays serving
    def stuck(argv: tuple[str, ...], env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "stop"):
            return 0, ""
        return handler(argv, env)

    assert await _pairing(settings, state, Runner(handler=stuck)).disable() is False

    settings.write_text("{broken", encoding="utf-8")
    unreadable = Runner(handler=lambda argv, env: (0, f"{_URL}\n"))
    assert await _pairing(settings, state, unreadable).disable() is False
    assert unreadable.calls == []


async def test_mutations_serialize_across_pairing_instances_with_a_file_lock(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    status = {"started": False, "started_count": 0}
    gate = asyncio.Event()
    entered = asyncio.Event()

    def handler(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        command = argv[1:]
        if command == ("service", "status"):
            return (0, f"{_URL}\n") if status["started"] else (0, "stopped\n")
        if command == ("service", "start"):
            status["started_count"] += 1
            status["started"] = True
            _write(state, _state_document())
            return 0, ""
        return 1, ""

    class GatedRunner(Runner):
        def __init__(self) -> None:
            super().__init__(handler=handler)

        async def __call__(self, argv: tuple[str, ...], environment: Any) -> tuple[int, str]:
            if argv[1:] == ("service", "start") and not status["started"]:
                entered.set()
                await gate.wait()
            return await super().__call__(argv, environment)

    runner = GatedRunner()
    first = _pairing(settings, state, runner)
    second = _pairing(settings, state, runner)
    one = asyncio.create_task(first.enable())
    await entered.wait()
    two = asyncio.create_task(second.enable())
    await asyncio.sleep(0.05)
    assert not two.done(), "the second instance did not wait for the cross-process lock"
    gate.set()
    assert await asyncio.gather(one, two) == [True, True]
    assert status["started_count"] == 1
    assert runner.max_concurrent == 1


async def test_pair_local_requires_a_verified_serving_reread(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    link = await pairing.pair(remote=False)
    assert link is not None and link.url == _LINK
    assert [call[1:] for call in runner.calls] == [
        ("service", "status"),
        ("pair",),
        ("service", "status"),
    ]

    # Pair command answering a link after the service stopped is not a usable result.
    stops_after = Runner(
        handler=lambda argv, env: (0, f"  {_LINK}\n") if argv[1:] == ("pair",) else (0, "stopped\n")
    )
    assert await _pairing(settings, state, stops_after).pair(remote=False) is None

    serving_until_pair = {"serving": True}

    def drops(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            if serving_until_pair["serving"]:
                return 0, f"{_URL}\n"
            return 0, "stopped\n"
        if argv[1:] == ("pair",):
            serving_until_pair["serving"] = False
            return 0, f"  {_LINK}\n"
        return 1, ""

    assert await _pairing(settings, state, Runner(handler=drops)).pair(remote=False) is None

    _write(settings, {"disabled": True})
    disabled = Runner(handler=_serving_handler(settings, state))
    assert await _pairing(settings, state, disabled).pair(remote=False) is None
    assert all(call[1:] != ("pair",) for call in disabled.calls)


async def test_remote_pair_is_held_until_od_11_qualifies_exposure(
    layout: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pairing_module, "REMOTE_EXPOSURE_QUALIFIED", False)
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    assert await pairing.pair(remote=True, confirmed=True) is None
    assert all(call[1:2] != ("pair",) for call in runner.calls)

    local = await pairing.pair(remote=False)
    assert local is not None and local.url == _LINK


async def test_pair_remote_needs_fresh_confirmation_valid_cleanup_and_verified_route(
    layout: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pairing_module, "REMOTE_EXPOSURE_QUALIFIED", True)
    settings, state = layout
    _write(
        settings,
        {"disabled": False, "remote": {"route": "old-route"}, "remoteAccepted": True},
    )
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    pairing = _pairing(settings, state, runner)

    # Stored remoteAccepted/route never substitutes for this call's fresh decision.
    assert await pairing.pair(remote=True) is None
    assert all(call[1:2] != ("pair",) for call in runner.calls)

    # Cleanup unavailable: no credential is issued and no pair command runs.
    blocked_cleanup = Runner(handler=_serving_handler(settings, state))
    assert (
        await _pairing(settings, state, blocked_cleanup, cleanup_check=lambda: False).pair(
            remote=True, confirmed=True
        )
        is None
    )
    assert all(call[1:2] != ("pair",) for call in blocked_cleanup.calls)

    # Broken route blocks before the command.
    _write(settings, {"disabled": False, "remote": {}})
    broken = Runner(handler=_serving_handler(settings, state))
    assert await _pairing(settings, state, broken).pair(remote=True, confirmed=True) is None
    assert all(call[1:2] != ("pair",) for call in broken.calls)

    # Confirmed call runs --remote --yes and re-reads a valid route before returning a link.
    _write(settings, {"disabled": False})
    link = await pairing.pair(remote=True, confirmed=True)
    assert link is not None and link.url == _LINK
    assert ("pair", "--remote", "--yes") in [call[1:] for call in runner.calls]
    config = json.loads(settings.read_text())
    assert config["remote"]["route"] == "route-new"

    # A command that mints a link without writing a valid route returns no credential and
    # is rolled back: the route is dropped and the credential is revoked.
    _write(settings, {"disabled": False})
    no_route_written = Runner(
        handler=lambda argv, env: (
            (0, f"  {_LINK}\n")
            if argv[1:] == ("pair", "--remote", "--yes")
            else _serving_handler(settings, state)(argv, env)
        )
    )

    def state_probe(url: str, password: str, pid: int, version: str) -> bool:
        del url, pid, version
        return password == json.loads(state.read_text()).get("password")

    no_route_written.probe_answer = state_probe
    assert (
        await _pairing(settings, state, no_route_written).pair(remote=True, confirmed=True) is None
    )
    rollback_commands = [call[1:] for call in no_route_written.calls]
    assert ("service", "unset", "password") in rollback_commands
    assert ("service", "restart") in rollback_commands

    # An exposure whose cleanup cannot be verified reports that explicitly.
    _write(settings, {"disabled": False})
    failed_cleanup = Runner(
        handler=lambda argv, env: (
            (0, f"  {_LINK}\n")
            if argv[1:] == ("pair", "--remote", "--yes")
            else _serving_handler(settings, state)(argv, env)
        )
    )
    failed_cleanup.probe_answer = state_probe

    def refuse_unset(argv: tuple[str, ...], env: Any) -> tuple[int, str]:
        if argv[1:] == ("pair", "--remote", "--yes"):
            config = json.loads(settings.read_text())
            config["remote"] = {"route": "exposed-before-failure"}
            _write(settings, config)
            return 1, ""
        if argv[1:] == ("service", "unset", "password"):
            return 1, ""
        return _serving_handler(settings, state)(argv, env)

    failed_cleanup.handler = refuse_unset
    with pytest.raises(HostPairingCleanupError):
        await _pairing(settings, state, failed_cleanup).pair(remote=True, confirmed=True)
    assert "remote" not in json.loads(settings.read_text())


async def test_route_disablement_and_client_revocation_are_distinct_and_verified(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False, "remote": {"route": "old-route"}})
    _write(state, _state_document())
    config = json.loads(settings.read_text())

    def stopped_disable_route(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, "stopped\n"
        if argv[1:] == ("service", "set", "remote", "false"):
            config.pop("remote", None)
            _write(settings, config)
            return 0, ""
        return 1, ""

    runner = Runner(handler=stopped_disable_route)
    assert await _pairing(settings, state, runner).disable_route() is True
    assert "remote" not in json.loads(settings.read_text())
    assert ("service", "set", "remote", "false") in [call[1:] for call in runner.calls]

    # A set command that does not remove the stored route is not success.
    _write(settings, {"disabled": False, "remote": {"route": "old-route"}})
    unchanged = Runner(
        handler=lambda argv, env: (0, "stopped\n") if argv[1:] == ("service", "status") else (0, "")
    )
    assert await _pairing(settings, state, unchanged).disable_route() is False

    # Revoking clients rotates the password and verifies the old one is refused.
    _write(settings, {"disabled": False, "password": "old-password"})
    _write(state, _state_document(password="old-password"))
    revoke_runner = Runner(handler=lambda argv, env: _revoke_handler(argv, env, settings, state))
    revoke_runner.probe_answer = lambda url, password, pid, version: (
        password == json.loads(state.read_text()).get("password")
    )
    assert await _pairing(settings, state, revoke_runner).revoke_clients() is True
    assert json.loads(settings.read_text()).get("password") == "new-password"

    # A rotation whose old password still answers the service is not revocation.
    _write(settings, {"disabled": False, "password": "old-password"})
    _write(state, _state_document(password="old-password"))
    still_works = Runner(handler=lambda argv, env: _revoke_handler(argv, env, settings, state))
    still_works.probe_answer = lambda url, password, pid, version: True
    assert await _pairing(settings, state, still_works).revoke_clients() is False

    # A rotation that produces the same password reports failure.
    _write(settings, {"disabled": False, "password": "old-password"})
    _write(state, _state_document(password="old-password"))

    def rotate_to_same(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, f"{_URL}\n"
        if argv[1:] == ("service", "unset", "password"):
            current = json.loads(settings.read_text())
            current.pop("password", None)
            _write(settings, current)
            return 0, ""
        if argv[1:] == ("service", "restart"):
            current = json.loads(settings.read_text())
            current["password"] = "old-password"
            _write(settings, current)
            return 0, ""
        return 1, ""

    assert await _pairing(settings, state, Runner(handler=rotate_to_same)).revoke_clients() is False

    # Stopping the process touches neither the route nor the password; it is not revocation.
    _write(
        settings,
        {
            "disabled": False,
            "password": "old-password",
            "remote": {"route": "old-route"},
        },
    )
    _write(state, _state_document(password="old-password"))
    running = {"serving": True}

    def stop_only(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return 0, f"{_URL}\n" if running["serving"] else (0, "stopped\n")
        if argv[1:] == ("service", "stop"):
            running["serving"] = False
            return 0, ""
        return 1, ""

    stop_runner = Runner(handler=stop_only)
    assert await _pairing(settings, state, stop_runner).disable() is True
    remaining = json.loads(settings.read_text())
    assert remaining["password"] == "old-password"
    assert remaining["remote"] == {"route": "old-route"}
    assert [call[1:] for call in stop_runner.calls] == [
        ("service", "status"),
        ("service", "stop"),
        ("service", "status"),
    ]


async def test_cleanup_ready_requires_a_writable_path_and_capability(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {})
    runner = Runner(handler=lambda argv, env: (0, "stopped\n"))
    assert (
        await OpenCodePairing(
            Path("/tools/opencode"),
            settings,
            state_path=state,
            run=runner,
            probe=runner.probe,
            listener=runner.listener,
        ).cleanup_ready()
        is True
    )
    assert (
        await OpenCodePairing(
            Path("/tools/opencode"),
            settings,
            state_path=state,
            run=runner,
            cleanup_check=lambda: False,
        ).cleanup_ready()
        is False
    )


async def test_a_non_loopback_state_url_is_refused_before_the_password_is_sent(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document(url="https://example.invalid:49374"))
    runner = Runner(handler=lambda argv, env: (0, f"{_URL}\n"))
    pairing = _pairing(settings, state, runner)

    reading = await pairing.reading()

    assert reading.availability is ServiceAvailability.UNREADABLE
    assert reading.state is PairingState.UNREADABLE
    assert runner.probe_calls == []


async def test_an_unreachable_identity_probe_is_unreadable_not_a_foreign_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tmp_path / ".config" / "opencode" / "service.json"
    state = tmp_path / ".local" / "state" / "opencode" / "service.json"
    settings.parent.mkdir(parents=True)
    state.parent.mkdir(parents=True)
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    monkeypatch.setattr(
        pairing_module,
        "_probe_identity_sync",
        lambda *args: pairing_module._ProbeOutcome.UNREACHABLE,
    )
    runner = Runner(handler=lambda argv, env: (0, f"{_URL}\n"), listening=True)
    pairing = OpenCodePairing(
        Path("/tools/opencode"),
        settings,
        state_path=state,
        run=runner,
        listener=runner.listener,
    )

    reading = await pairing.reading()

    assert reading.availability is ServiceAvailability.UNREADABLE
    assert reading.state is PairingState.UNREADABLE


async def test_an_oversized_settings_file_is_unreadable_without_full_read(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    settings.write_bytes(b"{" + b" " * MAXIMUM_SETTINGS_BYTES + b"}")
    runner = Runner(handler=lambda argv, env: (0, "stopped\n"))

    reading = await _pairing(settings, state, runner).reading()

    assert reading.configured is ServiceConfiguration.UNREADABLE
    assert reading.state is PairingState.UNREADABLE


async def test_a_busy_lock_reports_unavailable_instead_of_blocking_forever(
    layout: tuple[Path, Path],
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    status = {"started": False}
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow_start(argv: tuple[str, ...], _env: Any) -> tuple[int, str]:
        if argv[1:] == ("service", "status"):
            return (0, f"{_URL}\n") if status["started"] else (0, "stopped\n")
        if argv[1:] == ("service", "start"):
            entered.set()
            await gate.wait()
            status["started"] = True
            _write(state, _state_document())
            return 0, ""
        return 1, ""

    first = _pairing(settings, state, Runner(handler=lambda argv, env: (1, "")))
    first.run = slow_start
    second = _pairing(settings, state, Runner(handler=lambda argv, env: (1, "")))
    second.lock_timeout = 0.05
    running = asyncio.create_task(first.enable())
    await entered.wait()
    try:
        with pytest.raises(HostPairingLockError):
            await second.enable()
    finally:
        gate.set()
        await running


async def test_a_cancelled_wait_for_the_lock_never_takes_it(layout: tuple[Path, Path]) -> None:
    """A wait left running in a thread would take the lock later and hold it for good."""
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    holder, waiter, later = (
        _pairing(settings, state, Runner(handler=lambda argv, env: (0, f"{_URL}\n")))
        for _ in range(3)
    )
    later.lock_timeout = 0.5
    async with holder._mutation_slot():
        waiting = asyncio.create_task(waiter.enable())
        await asyncio.sleep(0.1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    await asyncio.sleep(0.1)

    assert await later.enable() is True


def _revoke_handler(
    argv: tuple[str, ...], _env: Any, settings: Path, state: Path
) -> tuple[int, str]:
    if argv[1:] == ("service", "status"):
        return 0, f"{_URL}\n"
    if argv[1:] == ("service", "unset", "password"):
        current = json.loads(settings.read_text())
        current.pop("password", None)
        _write(settings, current)
        return 0, ""
    if argv[1:] == ("service", "restart"):
        current = json.loads(settings.read_text())
        current["password"] = "new-password"
        _write(settings, current)
        _write(state, _state_document(password="new-password"))
        return 0, f"{_URL}\n"
    return 1, ""


async def test_qualification_subclass_is_the_only_path_that_issues_a_remote_link(
    layout: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Doubles first: production with the switch off refuses; the OD-11 subclass still pairs."""
    monkeypatch.setattr(pairing_module, "REMOTE_EXPOSURE_QUALIFIED", False)
    from opencode_pairing_qualification import QualificationOpenCodePairing

    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    runner = Runner(handler=_serving_handler(settings, state))
    production = _pairing(settings, state, runner)
    assert await production.pair(remote=True, confirmed=True) is None
    assert all(call[1:2] != ("pair",) for call in runner.calls)

    qualifier_runner = Runner(handler=_serving_handler(settings, state))
    qualifier = QualificationOpenCodePairing(
        Path("/tools/opencode"),
        settings,
        state_path=state,
        run=qualifier_runner,
        probe=qualifier_runner.probe,
        listener=qualifier_runner.listener,
    )
    link = await qualifier.pair(remote=True, confirmed=True)
    assert link is not None and link.url == _LINK
    assert ("pair", "--remote", "--yes") in [call[1:] for call in qualifier_runner.calls]
    # The qualification path still requires fresh confirmation and a valid cleanup path.
    _write(settings, {"disabled": False})
    assert await qualifier.pair(remote=True) is None
    blocked_runner = Runner(handler=_serving_handler(settings, state))
    blocked = QualificationOpenCodePairing(
        Path("/tools/opencode"),
        settings,
        state_path=state,
        run=blocked_runner,
        probe=blocked_runner.probe,
        listener=blocked_runner.listener,
        cleanup_check=lambda: False,
    )
    assert await blocked.pair(remote=True, confirmed=True) is None
    assert all(call[1:2] != ("pair",) for call in blocked_runner.calls)


async def test_local_pairing_refuses_unverified_link_origin(layout):
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    for url in ("https://example.invalid", "http://127.0.0.1:49999", "http://user@127.0.0.1:49374"):

        def handle(argv, env):
            if argv[1:] == ("pair",):
                return 0, url + "/auth/connect/synthetic"
            return _serving_handler(settings, state)(argv, env)

        assert await _pairing(settings, state, Runner(handler=handle)).pair(remote=False) is None


@pytest.mark.parametrize(
    ("holds", "availability"),
    [
        (False, ServiceAvailability.FOREIGN_LISTENER),
        (None, ServiceAvailability.UNREADABLE),
    ],
)
async def test_the_password_stays_here_unless_the_service_holds_its_port(
    layout: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, holds, availability
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False})
    _write(state, _state_document())
    monkeypatch.setattr(pairing_module, "holds_listener", lambda *_args: holds)

    def sent(*_args: object) -> None:
        raise AssertionError("the password was sent")

    monkeypatch.setattr(pairing_module.urllib.request, "build_opener", sent)
    pairing = _pairing(
        settings, state, Runner(handler=lambda argv, env: (0, f"{_URL}\n"), listening=True)
    )
    pairing.probe = None

    assert (await pairing.reading()).availability is availability


@pytest.mark.parametrize("outcome", list(pairing_module._ProbeOutcome))
async def test_only_a_refusal_by_the_service_proves_the_old_password_is_revoked(
    layout: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, outcome
) -> None:
    settings, state = layout
    _write(settings, {"disabled": False, "password": "old-password"})
    _write(state, _state_document(password="old-password"))
    runner = Runner(handler=lambda argv, env: _revoke_handler(argv, env, settings, state))
    pairing = _pairing(settings, state, runner)
    pairing.probe = None

    def probed(_url: str, password: str, *_rest: object):
        current = json.loads(state.read_text())["password"]
        return pairing_module._ProbeOutcome.VERIFIED if password == current else outcome

    monkeypatch.setattr(pairing_module, "_probe_identity_sync", probed)

    revoked = await pairing.revoke_clients()

    assert revoked is (outcome is pairing_module._ProbeOutcome.REJECTED)
