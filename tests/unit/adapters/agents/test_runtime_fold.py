"""The runtime fold: a provider opts in by declaring, and generation decides.

Task 2.1's claim is that composition knows no provider: it asks each descriptor's `runtime`
factories what this host has. These cases use a fake provider as well as OpenCode, because the
point is the fold rather than any one vertical -- and they pin the generations that must answer
nothing: v1, and a version nobody has probed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents import registry
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import (
    ProviderDescriptor,
    ProviderRuntime,
    RuntimeContext,
)

_OPENCODE = ProfileId("opencode")
_FAKE = ProfileId("fake")


class _Owner:
    """A stand-in for a servers owner; the fold only carries it to the control factory."""

    async def ensure(self, session_id, folder, environment, *, live=None):  # noqa: ANN001
        return None

    async def address(self, session_id):  # noqa: ANN001
        return None

    def held(self, session_id):  # noqa: ANN001
        return None

    def shares(self, session_id):  # noqa: ANN001
        return None

    async def end_turn(self, session_id):  # noqa: ANN001
        return True

    async def stop(self, session_id, *, failed_launch=False):  # noqa: ANN001
        return None

    def set_work_probe(self, probe):  # noqa: ANN001
        return None

    async def sweep(self, live):  # noqa: ANN001
        return None


def _contexts() -> list[RuntimeContext]:
    return []


def _fake_descriptor(*, servers: bool = True, pairing: bool = True) -> ProviderDescriptor:
    seen = _contexts()

    def build_servers(context: RuntimeContext):
        seen.append(context)
        return _Owner()

    def build_pairing(context: RuntimeContext):
        seen.append(context)
        return object()

    return ProviderDescriptor(
        _FAKE,
        "🧪",
        "Fake",
        runtime=ProviderRuntime(
            servers=build_servers if servers else None,
            control=(lambda owner, context: object()) if servers else None,
            host_pairing=build_pairing if pairing else None,
        ),
    )


def _fold(monkeypatch, *descriptors: ProviderDescriptor) -> tuple[dict, dict, object]:
    monkeypatch.setattr(registry, "provider_descriptors", lambda: descriptors)
    executables = {_FAKE: Path("/tools/fake")}
    versions = {_FAKE: "anything"}
    servers = registry.profile_servers(executables, versions, Path("/state"), {}, Path("/home"))
    controls = registry.profile_controls(
        servers, executables, versions, Path("/state"), {}, Path("/home")
    )
    pairing = registry.profile_pairing(executables, versions, Path("/home"), Path("/state"), {})
    return servers, controls, pairing


def test_a_declared_runtime_is_folded_without_naming_the_provider(monkeypatch) -> None:
    servers, controls, pairing = _fold(monkeypatch, _fake_descriptor())

    assert set(servers) == {"fake"}
    assert set(controls) == {_FAKE}
    assert pairing is not None


def test_a_provider_with_no_runtime_contributes_nothing(monkeypatch) -> None:
    servers, controls, pairing = _fold(
        monkeypatch,
        ProviderDescriptor(_FAKE, "🧪", "Fake"),
    )

    assert servers == {} and controls == {} and pairing is None


def test_a_generation_that_cannot_serve_answers_none(monkeypatch) -> None:
    """The version is the vertical's business; the fold only carries it in."""
    served = []

    def build_servers(context: RuntimeContext):
        if context.version != "v2":
            return None
        served.append(context)
        return _Owner()

    descriptor = ProviderDescriptor(
        _FAKE,
        "🧪",
        "Fake",
        runtime=ProviderRuntime(servers=build_servers),
    )
    monkeypatch.setattr(registry, "provider_descriptors", lambda: (descriptor,))
    executable = {_FAKE: Path("/tools/fake")}

    v1 = registry.profile_servers(executable, {_FAKE: "v1"}, Path("/state"), {}, Path("/home"))
    unknown = registry.profile_servers(executable, {}, Path("/state"), {}, Path("/home"))
    v2 = registry.profile_servers(executable, {_FAKE: "v2"}, Path("/state"), {}, Path("/home"))

    assert v1 == {} and unknown == {}
    assert set(v2) == {"fake"}


def test_opencode_on_the_measured_generation_offers_all_three(monkeypatch) -> None:
    executable = {_OPENCODE: Path("/tools/opencode")}

    servers = registry.profile_servers(
        executable, {_OPENCODE: "opencode v2.5.1"}, Path("/state"), {}, Path("/home")
    )
    controls = registry.profile_controls(
        servers, executable, {_OPENCODE: "opencode v2.5.1"}, Path("/state"), {}, Path("/home")
    )
    pairing = registry.profile_pairing(
        executable, {_OPENCODE: "opencode v2.5.1"}, Path("/home"), Path("/state"), {}
    )

    assert set(servers) == {"opencode"}
    assert set(controls) == {_OPENCODE}
    assert pairing is not None


def test_opencode_sessions_go_through_the_engine_choice(tmp_path: Path) -> None:
    """Both engines keep conversation owners where the host's hooks look for them."""
    from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines

    activity = tmp_path / "elsewhere"
    servers = registry.profile_servers(
        {_OPENCODE: Path("/tools/opencode")},
        {_OPENCODE: "opencode v2.5.1"},
        tmp_path / "state",
        {},
        tmp_path / "home",
        activity,
    )

    engines = servers["opencode"]
    assert isinstance(engines, OpenCodeEngines)
    assert engines.private.activity_directory == activity
    assert engines.shared.activity_directory == activity
    assert engines.pairing.settings_path == tmp_path / "home/.config/opencode/service.json"


def test_two_host_pairings_are_refused_rather_than_chosen(monkeypatch) -> None:
    second = ProviderDescriptor(
        ProfileId("other"),
        "🧪",
        "Other",
        runtime=ProviderRuntime(host_pairing=lambda context: object()),
    )
    monkeypatch.setattr(registry, "provider_descriptors", lambda: (_fake_descriptor(), second))

    with pytest.raises(ValueError, match="host pairing"):
        registry.profile_pairing(
            {_FAKE: Path("/tools/fake"), ProfileId("other"): Path("/tools/other")},
            {_FAKE: "v2", ProfileId("other"): "v2"},
            Path("/home"),
            Path("/state"),
            {},
        )
