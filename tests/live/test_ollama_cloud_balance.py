"""One real Ollama Cloud balance read with the key OpenCode stores (BL-168, master OD-15).

Runs only when both `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and `RA_OLLAMA_READ_BALANCE=1` are set.
It reads the `ollama-cloud` entry of OpenCode's `auth.json` in place, sends one
`GET https://ollama.com/api/balance` with it, follows no redirect, and prints only the shape
and the sanitized windows: no key, no `Authorization` text, no account id, no dollar figure.
Ollama documents two answers (docs.ollama.com/api/balance, read 2026-12-18): a monthly
allowance (`included.balance_usd`, `allowance_usd`, `period`) and a plan with session and
weekly limits (`included.session`, `included.weekly`). A third shape, a 401 or a 403 fails
the test: Stage 2 of the limits sub-plan rests on one of the two.

Set `RA_OLLAMA_RECEIPT` to a path to write the sanitized receipt there.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.live_acceptance

LIVE_FLAG = "REMOTE_AGENTS_LIVE_ACCEPTANCE"
READ_FLAG = "RA_OLLAMA_READ_BALANCE"
RECEIPT_VARIABLE = "RA_OLLAMA_RECEIPT"
_URL = "https://ollama.com/api/balance"
_AUTH = Path.home() / ".local" / "share" / "opencode" / "auth.json"
_CAP = 64 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


def _read_balance() -> tuple[int, dict[str, object]]:
    key = json.loads(_AUTH.read_text(encoding="utf-8"))["ollama-cloud"]["key"]
    request = urllib.request.Request(_URL, method="GET")
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    del key
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=5) as response:
            return response.status, json.loads(response.read(_CAP + 1)[:_CAP])
    except urllib.error.HTTPError as error:
        return error.code, {}


def _sanitized(body: dict[str, object]) -> dict[str, object]:
    included = body.get("included")
    assert isinstance(included, dict), "the answer has no `included` object"
    if "balance_usd" in included:
        allowance = float(included["allowance_usd"])
        balance = float(included["balance_usd"])
        period = included["period"]
        return {
            "shape": "monthly",
            "windows": [
                {
                    "label": "month",
                    "used_percent": round((allowance - balance) / allowance * 100, 1)
                    if allowance > 0
                    else None,
                    "starts_at": period["from"],
                    "resets_at": period["until"],
                }
            ],
        }
    if "session" in included:
        return {
            "shape": "legacy",
            "windows": [
                {
                    "label": label,
                    "used_percent": 100 - float(included[name]["remaining_percent"]),
                    "resets_at": included[name]["resets_at"],
                }
                for name, label in (("session", "5h"), ("weekly", "week"))
            ],
        }
    raise AssertionError(f"a third shape: `included` holds {sorted(included)}")


def test_ollama_cloud_balance_answers_one_of_the_two_documented_shapes() -> None:
    if os.environ.get(LIVE_FLAG) != "1" or os.environ.get(READ_FLAG) != "1":
        pytest.skip("the Ollama Cloud balance read spends one request of the owner's account")
    if not _AUTH.exists():
        pytest.skip(f"BLOCKED: no OpenCode login store at {_AUTH}")
    before = _AUTH.stat()

    status, body = _read_balance()

    after = _AUTH.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert status == 200, f"ollama.com answered {status}"
    receipt = _sanitized(body)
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
