"""Each hook licence declares the terminal-session flag its measured record supports."""

from __future__ import annotations

import re
from pathlib import Path

from remote_agents.adapters.agents.hook_licences import hook_licence

_ROOT = Path(__file__).resolve().parents[2]
_RECORD = _ROOT / "docs" / "acceptance-hook-terminal-sessions.md"
_AGY_RECORD = _ROOT / "docs" / "acceptance-agy-hooks.md"


def _verdicts() -> dict[str, bool]:
    sections = re.split(r"^## ", _RECORD.read_text(encoding="utf-8"), flags=re.MULTILINE)[1:]
    headings = {
        "claude": "Claude Code",
        "codex": "Codex ",
        "grok": "Grok Build",
    }
    found: dict[str, bool] = {}
    for section in sections:
        title = section.splitlines()[0]
        provider = next((name for name, start in headings.items() if title.startswith(start)), None)
        assert provider is not None, title
        verdicts = [line for line in section.splitlines() if line.startswith("Verdict: ")]
        assert len(verdicts) == 1, (title, verdicts)
        verdict = verdicts[0].split(" —", 1)[0]
        assert verdict in ("Verdict: keeps its terminal", "Verdict: does not"), verdict
        found[provider] = verdict == "Verdict: keeps its terminal"
    return found


def test_each_hook_licence_declares_the_terminal_flag_its_record_measured() -> None:
    verdicts = _verdicts()
    assert set(verdicts) == {"claude", "codex", "grok"}
    for provider, keeps in verdicts.items():
        licence = hook_licence(provider)
        assert licence is not None, provider
        assert licence.keeps_its_terminal is keeps, (
            f"{provider}'s licence says keeps_its_terminal={licence.keeps_its_terminal}, "
            f"its measured record says {keeps}"
        )


def test_antigravity_keeps_its_terminal_as_measured() -> None:
    text = _AGY_RECORD.read_text(encoding="utf-8")
    assert "A new conversation takes the session over at its first message" in text
    assert "An `agy` that a command of the turn ran | its own" in text
    licence = hook_licence("agy")
    assert licence is not None
    assert licence.keeps_its_terminal is True
