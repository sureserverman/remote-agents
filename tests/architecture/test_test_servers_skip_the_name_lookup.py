"""No test CI runs starts an HTTP server that looks its own address up.

`HTTPServer` asks for the host name of the address it binds. GitHub's macOS runners take about
35 seconds to answer that for 127.0.0.1, and the start of a test's server is waited for, so
nothing fails: 42 starts held one worker for 25 minutes, and every macOS release job from
v0.84.0 to v0.88.1 ran into its 30-minute limit
(`docs/acceptance-2026-12-21-macos-ci-timeout.md`).
"""

from __future__ import annotations

import re
import socket
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from loopback_http import LoopbackServer

_TESTS = Path(__file__).resolve().parents[1]
_HELPER = _TESTS / "support" / "loopback_http.py"

#: One started, or a class made from one.
_STARTS = re.compile(r"HTTPServer\(\(|class \w+\([^)]*HTTPServer\b")


def test_every_test_server_uses_the_one_that_asks_nobody() -> None:
    """The live tests are left out: CI does not run them. Text, since one server is a script."""
    offenders = [
        f"{path.relative_to(_TESTS)}:{number}"
        for path in sorted(_TESTS.rglob("*.py"))
        if not path.is_relative_to(_TESTS / "live") and path not in (_HELPER, Path(__file__))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _STARTS.search(line)
    ]
    assert not offenders, "use loopback_http.LoopbackServer:\n  " + "\n  ".join(offenders)


def test_that_server_asks_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    def asked(*_arguments: object) -> str:
        raise AssertionError("looked its own address up")

    monkeypatch.setattr(socket, "getfqdn", asked)
    monkeypatch.setattr(socket, "gethostbyaddr", asked)

    with LoopbackServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        assert server.server_port == server.server_address[1] != 0
