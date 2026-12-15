"""OpenCode pairing: the four readings, the two switches, and one link that is not kept.

The runner is faked, so these assert this module's decisions rather than a service: which
settings file outranks a status line, what a refused command answers, and that a link is
returned once and never printed or stored.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.ports.host_pairing import PairingState

_LINK = "http://127.0.0.1:49374/auth/connect/token-redacted"


def _pairing(
    tmp_path: Path,
    *,
    settings: dict | None = None,
    status: tuple[int, str] = (0, "stopped\n"),
    pair: tuple[int, str] = (0, f"\n  Open a link to connect. Links work once.\n\n  {_LINK}\n"),
) -> tuple[OpenCodePairing, list[tuple[str, ...]]]:
    settings_path = tmp_path / "service.json"
    if settings is not None:
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
    seen: list[tuple[str, ...]] = []

    async def run(argv):  # noqa: ANN001 - test double
        seen.append(argv)
        if argv[1] == "service":
            return status if argv[2] == "status" else (0, "")
        if argv[1] == "pair":
            return pair
        return 1, ""

    return OpenCodePairing(Path("/tools/opencode"), settings_path, run=run), seen


def test_a_running_service_reads_as_serving(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, status=(0, "http://127.0.0.1:49374\n"))

    reading = asyncio.run(pairing.reading())

    assert reading.state is PairingState.SERVING


def test_a_stopped_service_reads_as_stopped(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path)

    assert asyncio.run(pairing.reading()).state is PairingState.STOPPED


def test_a_disabled_setting_outranks_a_status_line(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, settings={"disabled": True}, status=(0, _LINK))

    assert asyncio.run(pairing.reading()).state is PairingState.DISABLED


def test_a_remote_route_is_reported_from_the_settings_file(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, settings={"remote": {"route": "f1bf"}})

    assert asyncio.run(pairing.reading()).remote_route is True


def test_a_command_that_will_not_answer_is_unreachable_never_off(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, status=(1, ""))

    assert asyncio.run(pairing.reading()).state is PairingState.UNREACHABLE


def test_pair_returns_the_link_once_and_asks_for_no_exposure(tmp_path: Path) -> None:
    pairing, seen = _pairing(tmp_path, status=(0, _LINK))

    link = asyncio.run(pairing.pair(remote=False))

    assert link is not None and link.url == _LINK
    assert seen[-1][1:] == ("pair",), "a local link is minted without --remote"


def test_pair_remote_asks_for_the_exposure_explicitly(tmp_path: Path) -> None:
    pairing, seen = _pairing(tmp_path)

    asyncio.run(pairing.pair(remote=True))

    assert seen[-1][1:] == ("pair", "--remote", "--yes")


def test_a_refused_pair_answers_nothing(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, pair=(1, "expose your server? pass --yes"))

    assert asyncio.run(pairing.pair(remote=True)) is None


def test_the_two_switches_run_the_service_verbs(tmp_path: Path) -> None:
    pairing, seen = _pairing(tmp_path)

    assert asyncio.run(pairing.enable())
    assert asyncio.run(pairing.disable())

    assert seen == [
        ("/tools/opencode", "service", "start"),
        ("/tools/opencode", "service", "stop"),
    ]


def test_the_link_is_taken_by_its_route_not_as_the_first_url(tmp_path: Path) -> None:
    """A newer CLI printing anything above the link must not have that read as the link."""
    output = f"  Upgrade available: https://example.invalid/download\n\n  {_LINK}\n"
    pairing, _ = _pairing(tmp_path, pair=(0, output))

    link = asyncio.run(pairing.pair(remote=False))

    assert link is not None and link.url == _LINK


def test_output_without_a_connect_route_mints_nothing(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path, pair=(0, "  http://127.0.0.1:49374/other\n"))

    assert asyncio.run(pairing.pair(remote=False)) is None


def test_the_link_never_prints_through_its_own_repr(tmp_path: Path) -> None:
    pairing, _ = _pairing(tmp_path)
    link = asyncio.run(pairing.pair(remote=False))

    assert link is not None
    assert _LINK not in repr(link)
    assert _LINK not in str(link)


def test_minting_and_reading_write_no_log_record_with_the_link(tmp_path: Path, caplog) -> None:
    import logging

    pairing, _ = _pairing(tmp_path, status=(0, _LINK), pair=(0, _LINK))
    with caplog.at_level(logging.DEBUG):
        asyncio.run(pairing.reading())
        asyncio.run(pairing.pair(remote=True))
        asyncio.run(pairing.enable())
        asyncio.run(pairing.disable())

    for record in caplog.records:
        assert _LINK not in record.getMessage()
        assert _LINK not in str(record.args or "")
