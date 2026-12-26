"""One real reading of the owner's Ollama Cloud plan, as an account of its own (master OD-10).

Runs only with `REMOTE_AGENTS_LIVE_ACCEPTANCE=1`, and sends one request: run it once, and not
again after a pass. It drives what `compose_backend` composes accounts with, over a scratch
`config.toml` that still states the plan as a value of OpenCode's switch, as the owner's file did
before 0.98.0. The key is read in place from OpenCode's own store. No agent's account is asked,
and nothing is written.

It prints the shape and the sanitized windows only: no key, no `Authorization` text, no account
id, no dollar figure. Ollama documents two answers (docs.ollama.com/api/balance, read
2026-12-18): session and weekly limits, or a monthly allowance. A third shape, a 401 or a 403
gives no window and fails.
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
from remote_agents.composition.limit_accounts import account_limits_reader, limit_accounts
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import AccountId, AccountLimits

pytestmark = pytest.mark.live_acceptance

_OLLAMA = AccountId("ollama-cloud")
_STORE = Path.home() / ".local" / "share" / "opencode" / "auth.json"
_OWNER_CONFIG = Path.home() / ".config" / "remote-agents" / "config.toml"


def _seen(path: Path) -> tuple[str, int] | None:
    """What tells a changed file, holding none of its text: a failure prints this."""
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def _receipt(answer: AccountLimits) -> str:
    return json.dumps(
        [
            {
                "label": window.label,
                "used_percent": round(window.used_percent, 2),
                "starts_at": window.starts_at.isoformat() if window.starts_at else None,
                "resets_at": window.resets_at.isoformat() if window.resets_at else None,
            }
            for window in answer.windows
        ],
        indent=2,
    )


async def test_the_owners_ollama_cloud_plan_is_read_as_its_own_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if not _STORE.exists():
        pytest.skip(f"BLOCKED: no OpenCode login store at {_STORE}")
    before = _seen(_STORE), _seen(_OWNER_CONFIG)
    config = tmp_path / "config.toml"
    config.write_text('[limits]\nopencode_limits_source = "ollama-cloud"\n', encoding="utf-8")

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

    agents = provider_descriptors(opencode_home=Path.home())
    keys = EnteredKeyFile(tmp_path / "account-keys.json")
    accounts = limit_accounts(config, agents, keys)
    switches = [
        await accounts[AccountId(each)].port.read() for each in ("ollama-cloud", "opencode")
    ]
    readings = await account_limits_reader(config, agents, no_agent, keys)()

    assert (_seen(_STORE), _seen(_OWNER_CONFIG)) == before, "a file of the owner's changed"
    assert switches == ["on", "off"]
    (answer,) = [reading for reading in readings if reading.account == _OLLAMA]
    assert asked == ["https://ollama.com/api/balance"]
    assert hosts == {"ollama.com"}
    assert answer.windows, f"no window: {answer.absence}, note {answer.note}"
    assert [window.label for window in answer.windows] in (["5h", "week"], ["month"])
    assert (answer.stale_source, answer.live) == ("Ollama API", False)
    receipt = _receipt(answer)
    # A bool, so a failing assertion can never print the key itself.
    leaked = json.loads(_STORE.read_text(encoding="utf-8"))["ollama-cloud"]["key"] in repr(readings)
    assert not leaked, "a reading holds the stored key"
    print(receipt)
