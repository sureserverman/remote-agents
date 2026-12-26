"""One real reading of the owner's OpenRouter account (master OD-11).

Runs only with `REMOTE_AGENTS_LIVE_ACCEPTANCE=1`, and sends two requests, neither with a prompt:
run it once, and not again after a pass. It drives what `compose_backend` composes accounts with,
over a scratch `config.toml` that turns OpenRouter on. The key is read in place from the store of
the first agent that holds one, OpenCode or Pi; with none the test skips and nothing is sent. No
agent's account is asked, and nothing is written.

It prints which figures were answered and the limit of the count: no key, no dollar figure, and
nothing that names the account.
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
from remote_agents.ports.limit_account import AccountId, Count, Money

pytestmark = pytest.mark.live_acceptance

_OPENROUTER = AccountId("openrouter")
_OWNERS = (
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
    Path.home() / ".pi" / "agent" / "auth.json",
    Path.home() / ".config" / "remote-agents" / "config.toml",
)


def _seen(path: Path) -> tuple[str, int] | None:
    """What tells a changed file, holding none of its text: a failure prints this."""
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


async def test_the_owners_openrouter_account_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    # The suite points Pi at an empty folder; this test is one of the two that read the real one.
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    agents = provider_descriptors(opencode_home=Path.home())
    stores = [agent.key_store for agent in agents if agent.key_store is not None]
    if not any(store.read(("openrouter",)) is not None for store in stores):
        pytest.skip("BLOCKED: neither OpenCode's store nor Pi's holds an OpenRouter key")
    before = [_seen(path) for path in _OWNERS]
    config = tmp_path / "config.toml"
    config.write_text('[limit_accounts]\nopenrouter = "on"\n', encoding="utf-8")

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
    (answer,) = [reading for reading in readings if reading.account == _OPENROUTER]
    assert asked == ["https://openrouter.ai/api/v1/key", "https://openrouter.ai/api/v1/credits"]
    assert hosts == {"openrouter.ai"}
    assert answer.absence is None, f"no reading: {answer.absence}, note {answer.note}"
    counts = [figure for figure in answer.figures if isinstance(figure, Count)]
    dollars = [figure for figure in answer.figures if isinstance(figure, Money)]
    assert [count.limit in (50, 1000) for count in counts] == [True]
    assert [figure.label for figure in dollars] == ["credit", "today", "month"]
    assert (answer.stale_source, answer.live) == ("OpenRouter API", False)
    receipt = json.dumps(
        {
            "count": {"limit": counts[0].limit, "resets_at": str(counts[0].resets_at)},
            "dollars": [figure.label for figure in dollars],
            "balance": "answered" if dollars[0].total is not None else "refused",
            "key": answer.key_label,
        },
        indent=2,
    )
    said = capsys.readouterr().out + repr(readings) + receipt
    # A bool, so a failing assertion can never print the key itself.
    leaked = any((store.read(("openrouter",)) or "\0") in said for store in stores)
    assert not leaked, "the output or a reading holds the stored key"
    with capsys.disabled():
        print(receipt)
