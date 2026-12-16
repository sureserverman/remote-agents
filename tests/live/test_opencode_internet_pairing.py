"""OD-11: an authorized internet-pairing drill on a disposable isolated host only.

Never runs in the normal suite. It skips unless BOTH `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and
`RA_OC_DISPOSABLE_INTERNET_TEST=1` are set, and once those are set it **fails closed**: it
refuses unless a disposable-host attestation names this host and confirms no owner data,
an independent client command is supplied and executable, and a verified revocation route
is recorded. It never falls back to the owner's service or credentials.

Attestation (JSON, `RA_OC_DISPOSABLE_ATTESTATION`):

    {"disposable_host": true, "hostname": "<this host>", "no_owner_data": true,
     "independent_client_verified": true, "revocation_route_verified": true,
     "out_of_band_shutdown_verified": true}

`RA_OC_DISPOSABLE_CLIENT_COMMAND` is the independent client argv prefix; the test appends
the minted pairing link URL. It exits zero only when the client can reach the route. After
the adapter disables the remote route and revokes clients, the same command must exit
non-zero. `RA_OC_DISPOSABLE_HOME` is the disposable HOME used for the service, never an
owner home. Cleanup runs unconditionally and is verified; if it cannot be verified the test
fails and reports that the disposable host must be isolated immediately.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.application.host_remote_control import pairing_link_is_local

pytestmark = pytest.mark.live_acceptance

LIVE_FLAG = "REMOTE_AGENTS_LIVE_ACCEPTANCE"
INTERNET_FLAG = "RA_OC_DISPOSABLE_INTERNET_TEST"
ATTESTATION_VARIABLE = "RA_OC_DISPOSABLE_ATTESTATION"
CLIENT_VARIABLE = "RA_OC_DISPOSABLE_CLIENT_COMMAND"
HOME_VARIABLE = "RA_OC_DISPOSABLE_HOME"
REQUIRED_TRUTHS = (
    "disposable_host",
    "no_owner_data",
    "independent_client_verified",
    "revocation_route_verified",
    "out_of_band_shutdown_verified",
)


def _require_prerequisites() -> tuple[Path, Path, tuple[str, ...], str]:
    if os.environ.get(LIVE_FLAG) != "1" or os.environ.get(INTERNET_FLAG) != "1":
        pytest.skip("internet pairing is a separate OD-11 disposable-host opt-in")
    attestation_path = os.environ.get(ATTESTATION_VARIABLE, "")
    if not attestation_path:
        pytest.fail("OD-11 refused: RA_OC_DISPOSABLE_ATTESTATION is required")
    path = Path(attestation_path)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            pytest.fail("OD-11 refused: attestation must be a small regular file")
        attestation: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        pytest.fail(f"OD-11 refused: attestation unreadable ({type(error).__name__})")
    if not isinstance(attestation, dict):
        pytest.fail("OD-11 refused: attestation is not an object")
    if any(attestation.get(name) is not True for name in REQUIRED_TRUTHS):
        pytest.fail("OD-11 refused: attestation does not confirm every prerequisite")
    if attestation.get("hostname") != socket.gethostname():
        pytest.fail("OD-11 refused: attestation names a different host")
    command = os.environ.get(CLIENT_VARIABLE, "").strip()
    if not command:
        pytest.fail("OD-11 refused: RA_OC_DISPOSABLE_CLIENT_COMMAND is required")
    argv = tuple(command.split())
    client = shutil.which(argv[0])
    if client is None:
        pytest.fail("OD-11 refused: the independent client command is not installed")
    home_text = os.environ.get(HOME_VARIABLE, "").strip()
    if not home_text:
        pytest.fail("OD-11 refused: RA_OC_DISPOSABLE_HOME is required")
    home = Path(home_text)
    if not home.is_dir() or home.is_symlink():
        pytest.fail("OD-11 refused: disposable HOME is missing or is a link")
    if home.resolve() == Path.home().resolve():
        pytest.fail("OD-11 refused: disposable HOME is the owner's home")
    if not shutil.which("opencode"):
        pytest.fail("OD-11 refused: OpenCode is not installed on the disposable host")
    return path, home, (client, *argv[1:]), home_text


def _client_can_reach(argv: tuple[str, ...], url: str) -> bool:
    try:
        completed = subprocess.run(
            [*argv, url],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


async def test_authorized_internet_pairing_reaches_and_revokes() -> None:
    _attestation, home, client, _home_text = _require_prerequisites()
    executable = Path(shutil.which("opencode") or "")
    environment = {
        key: os.environ[key]
        for key in (
            "PATH",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
            "ALL_PROXY",
        )
        if key in os.environ
    } | {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
    }
    settings = home / ".config" / "opencode" / "service.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    pairing = OpenCodePairing(executable, settings, environment=environment)
    started = False
    link = None
    failure: BaseException | None = None
    try:
        started = await pairing.enable()
        if not started:
            pytest.fail("OD-11 refused: the disposable shared service did not verify as serving")
        link = await pairing.pair(remote=True, confirmed=True)
        if link is None:
            pytest.fail("OD-11 refused: no internet pairing link was issued")
        if pairing_link_is_local(link.url):
            pytest.fail("OD-11 refused: the remote link was loopback")
        if not _client_can_reach(client, link.url):
            pytest.fail("OD-11 failed: the independent client could not reach the paired route")
        revoked = await pairing.revoke_clients()
        route_disabled = await pairing.disable_route()
        if not revoked or not route_disabled:
            pytest.fail("OD-11 failed: revocation or route disablement was not verified")
        if _client_can_reach(client, link.url):
            pytest.fail("OD-11 failed: the independent client could still reconnect after revoke")
    except BaseException as error:  # noqa: BLE001 - re-raised after cleanup is verified
        failure = error
    cleanup_failures: list[str] = []
    revoked = False
    route_disabled = False
    stopped = False
    try:
        revoked = await pairing.revoke_clients()
    except Exception as error:  # noqa: BLE001 - report the type, never provider text
        cleanup_failures.append(f"revoke raised {type(error).__name__}")
    try:
        route_disabled = await pairing.disable_route()
    except Exception as error:  # noqa: BLE001
        cleanup_failures.append(f"route disable raised {type(error).__name__}")
    try:
        stopped = await pairing.disable()
    except Exception as error:  # noqa: BLE001
        cleanup_failures.append(f"service disable raised {type(error).__name__}")
    if started and not revoked:
        cleanup_failures.append("client revocation was not verified")
    if not route_disabled:
        cleanup_failures.append("remote route disablement was not verified")
    if started and not stopped:
        cleanup_failures.append("disposable service stop was not verified")
    if link is not None and _client_can_reach(client, link.url):
        cleanup_failures.append("independent client could still reach the route")
    if cleanup_failures:
        pytest.fail(
            "OD-11 cleanup failed; isolate the disposable host immediately: "
            + "; ".join(cleanup_failures)
        )
    if failure is not None:
        raise failure
