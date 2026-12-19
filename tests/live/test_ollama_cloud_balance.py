"""One real Ollama Cloud balance read with the key OpenCode stores (BL-168, master OD-15).

Runs only when both `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and `RA_OLLAMA_READ_BALANCE=1` are set.
It asks the product reader, `OllamaCloudBalanceReader`, which reads the `ollama-cloud` entry
of OpenCode's `auth.json` in place, sends one `GET https://ollama.com/api/balance` with it and
follows no redirect. It prints only the shape and the sanitized windows: no key, no
`Authorization` text, no account id, no dollar figure.
Ollama documents two answers (docs.ollama.com/api/balance, read 2026-12-18): a monthly
allowance (`included.balance_usd`, `allowance_usd`, `period`) and a plan with session and
weekly limits (`included.session`, `included.weekly`). A third shape, a 401 or a 403 gives no
window and fails the test: Stage 2 of the limits sub-plan rests on one of the two.

Set `RA_OLLAMA_RECEIPT` to a path to write the sanitized receipt there.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode.ollama_usage import OllamaCloudBalanceReader

pytestmark = pytest.mark.live_acceptance

LIVE_FLAG = "REMOTE_AGENTS_LIVE_ACCEPTANCE"
READ_FLAG = "RA_OLLAMA_READ_BALANCE"
RECEIPT_VARIABLE = "RA_OLLAMA_RECEIPT"
_AUTH = Path.home() / ".local" / "share" / "opencode" / "auth.json"


def _receipt(answer) -> dict[str, object]:  # noqa: ANN001 - a port value in a live probe
    labels = [window.label for window in answer.windows]
    shape = {"5h": "legacy", "week": "legacy", "month": "monthly"}.get(labels[0], "unknown")
    return {
        "shape": shape,
        "source": answer.stale_source,
        "live": answer.live,
        "windows": [
            {
                "label": window.label,
                "used_percent": round(window.used_percent, 2),
                "starts_at": window.starts_at.isoformat() if window.starts_at else None,
                "resets_at": window.resets_at.isoformat() if window.resets_at else None,
            }
            for window in answer.windows
        ],
    }


def test_ollama_cloud_balance_answers_one_of_the_two_documented_shapes() -> None:
    if os.environ.get(LIVE_FLAG) != "1" or os.environ.get(READ_FLAG) != "1":
        pytest.skip("the Ollama Cloud balance read spends one request of the owner's account")
    if not _AUTH.exists():
        pytest.skip(f"BLOCKED: no OpenCode login store at {_AUTH}")
    before = _AUTH.stat()

    answer = OllamaCloudBalanceReader(home=Path.home()).limits()

    after = _AUTH.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert answer.windows, f"no window: {answer.absence}, note {answer.note}"
    assert answer.live is False
    assert answer.stale_source == "Ollama API"
    receipt = _receipt(answer)
    assert receipt["shape"] in {"legacy", "monthly"}
    text = json.dumps(receipt, indent=2)
    # A bool, so a failing assertion can never print the key itself.
    leaked = json.loads(_AUTH.read_text(encoding="utf-8"))["ollama-cloud"]["key"] in text
    assert not leaked, "the receipt holds the stored key"
    assert "authorization" not in text.lower()
    assert "bearer" not in text.lower()
    print(f"Shape: {receipt['shape']}")
    print(text)
    if path := os.environ.get(RECEIPT_VARIABLE):
        Path(path).write_text(text + "\n", encoding="utf-8")
