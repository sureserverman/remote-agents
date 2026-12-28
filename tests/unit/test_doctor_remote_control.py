"""`doctor` prints how Remote Control stands for each agent that has one for the whole computer."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents import bootstrap
from remote_agents.adapters.agents import registry
from remote_agents.domain.remote_control import HostConnection, HostRemoteControlStatus
from remote_agents.production import ProductionPaths

DECLARING = {
    str(descriptor.profile_id)
    for descriptor in registry.provider_descriptors()
    if descriptor.remote_control is not None
}


class _Control:
    def __init__(self, answer) -> None:
        self._answer = answer

    async def status(self) -> HostRemoteControlStatus:
        if isinstance(self._answer, Exception):
            raise self._answer
        if self._answer is None:
            await asyncio.sleep(30)
        return self._answer


def _lines(home: Path, monkeypatch, **answers) -> dict[str, str]:
    """No real program is asked: each declaring agent answers what `answers` gives it."""
    off = HostRemoteControlStatus.observed(HostConnection.DISABLED, server_name=None)

    def faked(descriptor):
        if descriptor.remote_control is None:
            return descriptor
        control = _Control(answers.get(str(descriptor.profile_id), off))
        return replace(
            descriptor, remote_control=replace(descriptor.remote_control, control=control)
        )

    built = tuple(faked(descriptor) for descriptor in registry.provider_descriptors())
    monkeypatch.setattr(registry, "provider_descriptors", lambda **_: built)
    return bootstrap._remote_control_lines(ProductionPaths.for_home(home))


def _read(connection: HostConnection, **said) -> HostRemoteControlStatus:
    return HostRemoteControlStatus.observed(connection, **{"server_name": None, **said})


def test_each_declaring_agent_has_a_line(tmp_path, monkeypatch) -> None:
    lines = _lines(tmp_path, monkeypatch, agy=_read(HostConnection.CONNECTED))
    assert set(lines) == DECLARING >= {"codex", "agy"}
    assert lines == dict.fromkeys(DECLARING, "off") | {"agy": "on"}


def test_a_reading_that_failed_is_unknown_and_says_why(tmp_path, monkeypatch) -> None:
    answer = _read(HostConnection.UNREACHABLE, reason="It did not answer in time.")
    lines = _lines(tmp_path, monkeypatch, agy=answer, codex=_read(HostConnection.UNREACHABLE))
    assert lines["agy"] == "unknown (It did not answer in time.)"
    assert lines["codex"] == "unknown"


@pytest.mark.parametrize("answer", [RuntimeError("a private word"), None], ids=["raises", "hangs"])
def test_one_that_cannot_be_read_costs_its_line_alone(
    tmp_path, monkeypatch, caplog, answer
) -> None:
    monkeypatch.setattr(bootstrap, "_REMOTE_CONTROL_TIMEOUT_SECONDS", 0.05)
    lines = _lines(tmp_path, monkeypatch, agy=answer)
    assert lines == dict.fromkeys(DECLARING, "off") | {"agy": "unknown"}
    assert "a private word" not in str(lines)


def test_the_name_of_the_computer_is_not_printed(tmp_path, monkeypatch) -> None:
    answer = _read(HostConnection.CONNECTED, server_name="a-named-computer")
    assert _lines(tmp_path, monkeypatch, agy=answer)["agy"] == "on"
