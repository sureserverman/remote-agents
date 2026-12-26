"""One real reading of the owner's OpenCode Go plan (master OD-12).

Runs only with `REMOTE_AGENTS_LIVE_ACCEPTANCE=1`, and sends one request, with no prompt: run it
once, and not again after a pass. It drives what `compose_backend` composes accounts with, over a
scratch `config.toml` that turns OpenCode Go on. The key is read in place from Pi's store. No
agent's account is asked, and nothing is written.

OpenCode does not document the call (`docs/acceptance-opencode-go-usage.md`): a failure here may
be the service's change and no fault of this project. It prints which windows were answered and
when each is set back: no key, no share used, and nothing that names the account.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
from pathlib import Path

import pytest

from remote_agents.adapters.accounts import http
from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.composition.limit_accounts import account_limits_reader
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import AccountId

pytestmark = pytest.mark.live_acceptance

_GO = AccountId("opencode-go")
_OWNERS = (
    Path.home() / ".pi" / "agent" / "auth.json",
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
    Path.home() / ".config" / "remote-agents" / "config.toml",
)


def _seen(path: Path) -> tuple[str, int] | None:
    """What tells a changed file, holding none of its text: a failure prints this."""
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


async def test_the_owners_opencode_go_plan_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    # The suite points Pi at an empty folder; this test reads the real one.
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    agents = provider_descriptors(opencode_home=Path.home())
    stores = [agent.key_store for agent in agents if agent.key_store is not None]
    if not any(store.read(("opencode-go",)) is not None for store in stores):
        pytest.skip("BLOCKED: neither Pi's store nor OpenCode's holds an OpenCode Go key")
    before = [_seen(path) for path in _OWNERS]
    config = tmp_path / "config.toml"
    config.write_text('[limit_accounts]\nopencode-go = "on"\n', encoding="utf-8")

    asked: list[str] = []
    hosts: set[str] = set()
    really_open, really_resolve = http._open, socket.getaddrinfo

    def opening(request, timeout):  # noqa: ANN001, ANN202
        asked.append(request.full_url)
        return really_open(request, timeout)

    def resolving(host, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        hosts.add(str(host))
        return really_resolve(host, *args, **kwargs)

    monkeypatch.setattr(http, "_open", opening)
    monkeypatch.setattr(socket, "getaddrinfo", resolving)

    async def no_agent() -> tuple[AgentLimits, ...]:
        return ()

    keys = EnteredKeyFile(tmp_path / "account-keys.json")
    readings = await account_limits_reader(config, agents, no_agent, keys)()

    assert [_seen(path) for path in _OWNERS] == before, "a file of the owner's changed"
    (answer,) = [reading for reading in readings if reading.account == _GO]
    assert asked == ["https://opencode.ai/zen/go/v1/usage"]
    assert hosts == {"opencode.ai"}
    assert answer.absence is None, f"no reading: {answer.absence}, note {answer.note}"
    assert [window.label for window in answer.windows] == ["5h", "week", "month"]
    assert all(window.resets_at is not None for window in answer.windows)
    assert (answer.stale_source, answer.live) == ("OpenCode Go API", False)
    receipt = json.dumps(
        {
            "windows": {window.label: str(window.resets_at) for window in answer.windows},
            "key": answer.key_label,
        },
        indent=2,
    )
    said = capsys.readouterr().out + repr(readings) + receipt
    # A bool, so a failing assertion can never print the key itself.
    leaked = any((store.read(("opencode-go",)) or "\0") in said for store in stores)
    assert not leaked, "the output or a reading holds the stored key"
    with capsys.disabled():
        print(receipt)
