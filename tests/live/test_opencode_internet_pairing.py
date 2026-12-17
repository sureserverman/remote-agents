"""OD-11: an authorized internet-pairing drill on a disposable isolated host only.

Never runs in the normal suite. It skips unless BOTH `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and
`RA_OC_DISPOSABLE_INTERNET_TEST=1` are set, and once those are set it **fails closed**: it
refuses unless a disposable-host attestation names this host and confirms no owner data,
an independent client command is supplied and executable, and a verified revocation route
is recorded. It never falls back to the owner's service or credentials.

Attestation (JSON, `RA_OC_DISPOSABLE_ATTESTATION`):

    {"disposable_host": true, "hostname": "<this host>", "no_owner_data": true,
     "independent_client_verified": true, "revocation_route_verified": true,
     "out_of_band_shutdown_verified": true, "target_session_id": "<intended session>"}

`RA_OC_DISPOSABLE_CLIENT_COMMAND` is the independent client argv prefix. It is invoked with no
arguments; the link URL and any action nonce arrive as one JSON object on stdin so no one-use
secret is ever put in argv or the environment. It must exit zero and print one JSON object on
stdout with a `result` field:

* `{"action": "redeem_and_act", "link": "<url>", "session": "<id>", "nonce": "<token>"}`:
  redeem the one-use link, perform the controlled action in the intended session and answer
  `{"result": "actioned", "session": "<id>", "nonce": "<token>"}`; a consumed or rejected link
  answers `{"result": "link_rejected"}`.
* `{"action": "act", "session": "<id>", "nonce": "<token>"}`: use the client's stored pairing
  to act again, answering `{"result": "actioned", ...}` or, only on a real authentication
  refusal from a reachable service, `{"result": "rejected"}`.
* `{"action": "probe_route", "url": "<url>"}`: answer `{"result": "reachable"}` or, only when
  the connection is explicitly refused/reset rather than timing out, `{"result": "unreachable",
  "reason": "connection_refused" | "connection_reset"}`.

Anything else -- timeout, non-zero exit, unreadable/malformed output, a network or DNS fault --
is **inconclusive** and never evidence of a controlled rejection or a shut-down route.
`RA_OC_DISPOSABLE_HOME` is the disposable HOME used for the service, never an owner home.
Cleanup runs unconditionally and is verified; if it cannot be verified the test fails and
reports that the disposable host must be isolated immediately.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest
from opencode_pairing_qualification import QualificationOpenCodePairing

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
_SESSION_TOKEN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$")
_CLIENT_TIMEOUT_SECONDS = 30


class Inconclusive(Exception):
    """The independent probe did not establish a controlled outcome."""


def _require_prerequisites() -> tuple[Path, Path, tuple[str, ...], str, str]:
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
    target_session = attestation.get("target_session_id")
    if not isinstance(target_session, str) or not _SESSION_TOKEN.fullmatch(target_session):
        pytest.fail("OD-11 refused: attestation names no valid intended session")
    command = os.environ.get(CLIENT_VARIABLE, "").strip()
    if not command:
        pytest.fail("OD-11 refused: RA_OC_DISPOSABLE_CLIENT_COMMAND is required")
    try:
        argv = tuple(shlex.split(command))
    except ValueError:
        pytest.fail("OD-11 refused: the independent client command does not parse")
    if not argv:
        pytest.fail("OD-11 refused: RA_OC_DISPOSABLE_CLIENT_COMMAND is empty")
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
    return path, home, (client, *argv[1:]), home_text, target_session


def _run_client(prefix: tuple[str, ...], request: dict[str, object]) -> dict[str, object]:
    """Run the independent client with the request on stdin; classification or Inconclusive.

    The link is deliberately never an argv entry or an environment value: it is written only to
    the child's stdin. Anything that does not come back as a zero-exit JSON object with a
    recognised result is an infrastructure fault, never a product verdict.
    """
    try:
        completed = subprocess.run(
            [*prefix],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            timeout=_CLIENT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise Inconclusive(f"client did not complete ({type(error).__name__})") from None
    if completed.returncode != 0:
        raise Inconclusive(f"client exited {completed.returncode} without a classified result")
    try:
        answer = json.loads(completed.stdout)
    except ValueError:
        raise Inconclusive("client output was not one JSON object") from None
    if not isinstance(answer, dict) or not isinstance(answer.get("result"), str):
        raise Inconclusive("client output carried no result field")
    if answer["result"] == "inconclusive":
        raise Inconclusive("client reported an inconclusive probe")
    return answer


def _link_shut_down(prefix: tuple[str, ...], url: str) -> bool:
    """True only on explicit connection refusal/reset; any fault is inconclusive."""
    answer = _run_client(prefix, {"action": "probe_route", "url": url})
    if answer.get("result") == "reachable":
        return False
    if answer.get("result") == "unreachable" and answer.get("reason") in {
        "connection_refused",
        "connection_reset",
    }:
        return True
    raise Inconclusive("client did not establish that the route is shut down")


async def test_authorized_internet_pairing_reaches_and_revokes() -> None:
    _attestation, home, client, _home_text, target_session = _require_prerequisites()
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
    # Only after every disposable-host prerequisite above passed; production guard untouched.
    pairing = QualificationOpenCodePairing(executable, settings, environment=environment)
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
        first_nonce = secrets.token_hex(16)
        try:
            first = _run_client(
                client,
                {
                    "action": "redeem_and_act",
                    "link": link.url,
                    "session": target_session,
                    "nonce": first_nonce,
                },
            )
            if (
                first.get("result") != "actioned"
                or first.get("session") != target_session
                or first.get("nonce") != first_nonce
            ):
                pytest.fail(
                    "OD-11 failed: no distinct evidence of the controlled action in the "
                    "intended session"
                )
            reachable = _run_client(client, {"action": "probe_route", "url": link.url})
            if reachable.get("result") != "reachable":
                raise Inconclusive("route was not proven reachable before link replay")
            replay = _run_client(
                client,
                {
                    "action": "redeem_and_act",
                    "link": link.url,
                    "session": target_session,
                    "nonce": secrets.token_hex(16),
                },
            )
            if replay.get("result") != "link_rejected":
                pytest.fail("OD-11 failed: the already redeemed link was not refused")
            revoked = await pairing.revoke_clients()
            if not revoked:
                pytest.fail("OD-11 failed: client revocation was not verified")
            after = _run_client(
                client,
                {"action": "act", "session": target_session, "nonce": secrets.token_hex(16)},
            )
            if after.get("result") != "rejected":
                pytest.fail(
                    "OD-11 failed: the already redeemed client was not rejected while the "
                    "service was reachable"
                )
            route_disabled = await pairing.disable_route()
            if not route_disabled:
                pytest.fail("OD-11 failed: independent remote route disablement was not verified")
            if not _link_shut_down(client, link.url):
                pytest.fail("OD-11 failed: the independent route was still reachable")
        except Inconclusive as error:
            pytest.fail(f"OD-11 inconclusive: {error}")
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
    if link is not None:
        try:
            if not _link_shut_down(client, link.url):
                cleanup_failures.append("independent client could still reach the route")
        except Inconclusive as error:
            cleanup_failures.append(f"route shutdown could not be verified ({error})")
    if cleanup_failures:
        pytest.fail(
            "OD-11 cleanup failed; isolate the disposable host immediately: "
            + "; ".join(cleanup_failures)
        )
    if failure is not None:
        raise failure
