"""A Grok that a usage limit stopped leaves evidence for BL-112, and nothing the owner wrote.

No real limit has been seen (OD-25: none is provoked). The payload's fields are Grok's own hook
document's (2.0.25, `10-hooks.md`): `error`, `errorDetails`, `lastAssistantMessage`,
`subagentType`. The screens are the recorded ones, with a limit's sentence written into them.
"""

from __future__ import annotations

import io
import json
import stat
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
from cursor_generation import runs_grok
from owner_channels import channels_over

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.cursor.grok_hooks import HOOK_LICENCE
from remote_agents.adapters.agents.cursor.limit_evidence import limit_payload, limit_screen
from remote_agents.adapters.agents.evidence_files import (
    EVIDENCE_DIRECTORY,
    FileEvidence,
    add_screens,
)
from remote_agents.adapters.agents.registry import profile_composers
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.activity import drain_activity
from remote_agents.composition.service import ServiceComposition, _watch_activity_once
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

from .test_grok_context_reading import Pane

_FIXTURES = Path(__file__).resolve().parents[4] / "fixtures" / "grok_migration"
_SESSION = "0badcafe-0000-4000-8000-000000000001"
_NOON = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
_PROMPT = "refactor the secret billing module"


def _payload(**changed: object) -> dict[str, object]:
    return {
        "hookEventName": "stop_failure",
        "hook_event_name": "StopFailure",
        "sessionId": "c0ffee00-0000-4000-8000-000000000002",
        "session_id": "c0ffee00-0000-4000-8000-000000000002",
        "promptId": "7",
        "cwd": "/home/someone/projects/billing",
        "transcript_path": "/home/someone/.grok/sessions/x.jsonl",
        "prompt": _PROMPT,
        "error": "rate_limit",
        "errorDetails": "429: monthly limit reached for someone@example.com, resets Jan 1",
        "lastAssistantMessage": "You've hit your usage limit. It resets on Jan 1.",
        **changed,
    }


def _report(
    directory: Path,
    payload: dict[str, object],
    at: datetime = _NOON,
    session: str = _SESSION,
) -> None:
    assert (
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode()),
            activity_directory=directory,
            environment={SESSION_ID_VARIABLE: session},
            licence=lambda: HOOK_LICENCE,
            now=lambda: at,
        )
        == 0
    )


class _Notifier:
    def __init__(self) -> None:
        self.delivered: list = []

    async def deliver(self, activities) -> None:
        self.delivered.extend(activities)


def _terminal(pane: Pane) -> TmuxTerminal:
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-limit-evidence", pane),
        {},
        {},
        startup_timeout=0.05,
        composers=profile_composers(),
        generation_of=runs_grok,
    )


def _kept(directory: Path) -> list[Path]:
    return sorted((directory / EVIDENCE_DIRECTORY).glob("*.json"))


def test_a_rate_limit_keeps_its_own_words_and_none_of_the_owner_s(tmp_path: Path) -> None:
    _report(tmp_path, _payload())

    (kept,) = _kept(tmp_path)
    text = kept.read_text(encoding="utf-8")
    document = json.loads(text)
    assert document["payload"]["error"] == "rate_limit"
    assert "usage limit. It resets on Jan 1." in document["payload"]["lastAssistantMessage"]
    assert "monthly limit reached" in document["payload"]["errorDetails"]
    assert "prompt" in document["fields"], "which fields a real one carries is evidence"
    for private in (_PROMPT, "someone@example.com", "/home/someone", "c0ffee00"):
        assert private not in text
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600


def test_an_error_that_quotes_the_prompt_loses_it(tmp_path: Path) -> None:
    _report(tmp_path, _payload(errorDetails=f"429 while running: {_PROMPT}"))

    (kept,) = _kept(tmp_path)
    assert _PROMPT not in kept.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "error",
    [
        "authentication_failed",
        "invalid_request",
        "server_error",
        "max_output_tokens",
        "unknown",
        None,
        ["rate_limit"],
    ],
)
def test_any_other_class_keeps_nothing(tmp_path: Path, error: object) -> None:
    _report(tmp_path, _payload(error=error))

    assert _kept(tmp_path) == []


def test_another_event_naming_a_rate_limit_keeps_nothing(tmp_path: Path) -> None:
    _report(tmp_path, _payload(hook_event_name="StopCancelled", hookEventName="stop_cancelled"))

    assert _kept(tmp_path) == []


def test_a_session_leaves_at_most_one_an_hour(tmp_path: Path) -> None:
    for minutes in (0, 1, 59):
        _report(tmp_path, _payload(), _NOON + timedelta(minutes=minutes))
    assert len(_kept(tmp_path)) == 1

    _report(tmp_path, _payload(), _NOON + timedelta(minutes=61))
    assert len(_kept(tmp_path)) == 2


def test_no_stop_is_declared_from_it(tmp_path: Path) -> None:
    """No limit is measured, so nothing tells the owner there was one (DEC-061)."""
    _report(tmp_path, _payload())

    assert drain_activity(tmp_path) == ()


def test_evidence_that_cannot_be_kept_costs_the_hook_nothing(tmp_path: Path, monkeypatch) -> None:
    """The hook still answers 0, and the turn it reported is over."""
    from remote_agents.adapters.agents.turn_markers import FileTurnMarkers

    markers = FileTurnMarkers(tmp_path)
    markers.start(_SESSION, owner="c0ffee00-0000-4000-8000-000000000002")
    tried: list[str] = []

    def full_disk(self, session_id: str, *_rest: object) -> None:
        tried.append(session_id)
        raise OSError("no space left on device")

    monkeypatch.setattr(FileEvidence, "keep", full_disk)

    _report(tmp_path, _payload())

    assert tried == [_SESSION]

    assert markers.started_at(_SESSION) is None


@pytest.mark.parametrize(
    ("text", "private"),
    [
        ("Usage limit reached in cwd:/home/someone/billing", "someone"),
        ("Usage limit reached, see file:///home/someone/billing/a.py", "someone"),
        ("Usage limit reached in /home/someone/My Client/billing", "Client"),
        ("Usage limit reached in /home/someone/Acme Client Work/billing", "Work"),
        ("Usage limit reached in /home/someone/Client Alpha", "Alpha"),
        ("Usage limit reached in ./clients/acme", "acme"),
        ("Usage limit reached in ../acme/billing", "acme"),
        ("Usage limit reached in clients/acme", "acme"),
        ("Usage limit reached in ~someone/acme", "acme"),
        ("Usage limit reached in acme.example/billing", "acme"),
        ("Usage limit reached in cwd:clients/acme", "acme"),
        ("Here is the refactored billing module. Usage limit reached.", "refactored"),
        ("I moved the invoices table.\nUsage limit reached.", "invoices"),
    ],
)
def test_only_the_sentence_of_a_limit_is_kept(tmp_path: Path, text: str, private: str) -> None:
    """Grok's document calls `lastAssistantMessage` the error's text; no run has shown it is not
    the answer the limit cut short."""
    _report(tmp_path, _payload(lastAssistantMessage=text, errorDetails=text))

    (kept,) = _kept(tmp_path)
    document = kept.read_text(encoding="utf-8")
    assert "Usage limit reached" in document
    assert private not in document


@pytest.mark.parametrize(
    "sentence",
    [
        "Usage limit reached: 100 requests/day, see https://grok.com/limits.",
        "Rate limit exceeded at 5.5 tokens/min.",
        "Your credits reset on 12/24/2026, see grok.com/plans.",
    ],
)
def test_a_rate_and_a_web_address_are_not_paths(tmp_path: Path, sentence: str) -> None:
    _report(tmp_path, _payload(lastAssistantMessage=sentence))

    (kept,) = _kept(tmp_path)
    assert sentence in kept.read_text(encoding="utf-8")


def test_a_path_ends_with_its_sentence(tmp_path: Path) -> None:
    _report(tmp_path, _payload(lastAssistantMessage="Limit hit in /srv/a.b/My X. Resets at 5pm."))

    (kept,) = _kept(tmp_path)
    assert "Limit hit in <path>. Resets at 5pm." in kept.read_text(encoding="utf-8")


def test_a_long_hostile_text_is_cut_quickly(tmp_path: Path) -> None:
    """The hook runs inside the agent's own turn."""
    started = monotonic()
    for text in ("a" * 30_000, "a/" * 15_000, "/a " * 10_000, "a.b-" * 7_500, "~" * 30_000):
        limit_payload(
            {"hook_event_name": "StopFailure", "error": "rate_limit", "errorDetails": text}
        )

    assert monotonic() - started < 3


def test_a_thought_or_a_command_about_limits_keeps_no_word() -> None:
    kept = limit_screen("  ┃  the client's usage limit\n     You've hit your usage limit.\n" + _BOX)

    assert "client" not in kept and "You've hit your usage limit." in kept


# --- the screen beside it ------------------------------------------------------------------


def _limited(name: str) -> str:
    screen = (_FIXTURES / name).read_text(encoding="utf-8")
    head, box, foot = screen.rpartition("  ╭")
    return f"{head}     You've hit your usage limit. It resets on Jan 1.\n{box}{foot}"


def test_the_screen_keeps_the_limit_s_words_and_the_layout() -> None:
    screen = _limited("signed_in_draft_100.txt")

    kept = limit_screen(screen)

    assert "You've hit your usage limit. It resets on Jan 1." in kept
    assert [len(row) for row in kept.split("\n")] == [len(row) for row in screen.split("\n")]
    assert "  │ ❯ " in kept, "whether the composer holds a draft is what BL-112 asks"
    assert "Shift+Tab:mode" in kept


@pytest.mark.parametrize(
    ("name", "private"),
    [
        ("signed_in_draft_100.txt", "draft marker only"),
        ("signed_in_quoted_prompt_100.txt", "Reply with exactly"),
        ("signed_in_quoted_prompt_100.txt", "/fixture/workspace"),
        ("signed_in_quoted_prompt_100.txt", "I can't reply"),
    ],
)
def test_the_screen_keeps_no_words_of_the_conversation(name: str, private: str) -> None:
    screen = _limited(name)
    assert private in screen

    assert private not in limit_screen(screen)


def test_a_prompt_about_limits_is_still_the_owner_s() -> None:
    screen = (
        "  /w                                   17k / 256k │ [Dashboard]\n"
        "     ❯ fix the rate limit bug in billing       4:45 PM\n"
        "       and the usage limit page\n"
        "     You've hit your usage limit.\n"
        "  ╭───────────────────────────────╮\n"
        "  │ ❯ now raise the limit         │\n"
        "  ╰───────────────────────────────╯\n"
        "  Shift+Tab:mode\n"
    )

    kept = limit_screen(screen)

    assert "You've hit your usage limit." in kept
    for private in ("billing", "usage limit page", "raise the limit"):
        assert private not in kept


_BOX = (
    "  ╭───────────────────────────────╮\n"
    "  │ ❯                             │\n"
    "  ╰────────────────── Grok 4.7 ───╯\n"
)


def test_an_answer_about_limits_is_not_the_limit() -> None:
    """The prompt has scrolled off, and the answer speaks of limits itself. Only the last block
    above the box is read for the limit's words."""
    screen = (
        "     The billing quota resets when the invoice is paid.\n"
        "\n"
        "     You've hit your usage limit.\n"
        "\n" + _BOX
    )

    kept = limit_screen(screen)

    assert "You've hit your usage limit." in kept
    assert "invoice" not in kept


def test_a_long_prompt_whose_start_scrolled_off_is_still_the_owner_s() -> None:
    kept = limit_screen("       and raise the usage limit of the client\n\n" + _BOX)

    assert "client" not in kept


def test_a_status_line_is_not_a_hint_of_grok_s() -> None:
    kept = limit_screen(
        "     You've hit your usage limit.\n"
        + _BOX
        + "  someone@host:~/dev/client-x  main\n  Shift+Tab:mode  │  Ctrl+x:shortcuts\n"
    )

    assert "client" not in kept and "someone" not in kept
    assert "  Shift+Tab:mode  │  Ctrl+x:shortcuts" in kept


async def test_one_record_that_cannot_be_looked_at_holds_up_no_other(tmp_path: Path) -> None:
    other = "0badcafe-0000-4000-8000-000000000009"
    _report(tmp_path, _payload(), _NOON)
    _report(tmp_path, _payload(), _NOON + timedelta(seconds=1), session=other)

    async def look(session) -> str:
        if str(session) == _SESSION:
            raise RuntimeError("tmux went away")
        return "a screen\n"

    await add_screens(FileEvidence(tmp_path), look, now=lambda: _NOON + timedelta(seconds=2))

    assert [session for session, _name in FileEvidence(tmp_path).without_screen()] == [_SESSION]


def test_the_screen_is_saved_beside_the_payload_once(tmp_path: Path) -> None:
    _report(tmp_path, _payload())
    evidence = FileEvidence(tmp_path)

    ((session, name),) = evidence.without_screen()
    assert session == _SESSION
    evidence.add_screen(name, "the screen\n")

    (kept,) = _kept(tmp_path)
    screen = kept.with_suffix(".screen.txt")
    assert screen.read_text(encoding="utf-8") == "the screen\n"
    assert stat.S_IMODE(screen.stat().st_mode) == 0o600
    assert evidence.without_screen() == ()


def test_only_the_newest_few_are_kept(tmp_path: Path) -> None:
    for hours in range(25):
        _report(tmp_path, _payload(), _NOON + timedelta(hours=2 * hours))
        for _session, name in FileEvidence(tmp_path).without_screen():
            FileEvidence(tmp_path).add_screen(name, "s\n")

    assert len(_kept(tmp_path)) == 20
    assert len(list((tmp_path / EVIDENCE_DIRECTORY).iterdir())) == 40


# --- the service's half ---------------------------------------------------------------------


async def test_the_activity_pass_puts_the_redacted_screen_beside_it(tmp_path: Path) -> None:
    """One pass of the service over a real terminal adapter: the pane is looked at once, the
    owner is told nothing, and the next pass looks at nothing."""
    pane = Pane(_limited("signed_in_quoted_prompt_100.txt"))
    _report(tmp_path, _payload(), session=str(pane.session_id))
    notifier = _Notifier()
    composition = ServiceComposition(
        channels_over(SimpleNamespace(notifier=notifier)),
        None,
        None,
        activity_directory=tmp_path,
        limit_evidence=partial(
            add_screens,
            FileEvidence(tmp_path),
            _terminal(pane).limit_evidence_screen,
            now=lambda: _NOON + timedelta(seconds=3),
        ),
    )

    await _watch_activity_once(composition)
    await _watch_activity_once(composition)

    (kept,) = _kept(tmp_path)
    text = kept.with_suffix(".screen.txt").read_text(encoding="utf-8")
    assert text.startswith("3 s after the stop\n")
    assert "You've hit your usage limit. It resets on Jan 1." in text
    assert "Reply with exactly" not in text
    assert pane.captures == 1
    assert notifier.delivered == []


async def test_a_screen_seen_long_after_the_stop_is_not_kept_as_its_screen(tmp_path: Path) -> None:
    pane = Pane(_limited("signed_in_draft_100.txt"))
    _report(tmp_path, _payload(), session=str(pane.session_id))
    evidence = FileEvidence(tmp_path)

    await add_screens(
        evidence,
        _terminal(pane).limit_evidence_screen,
        now=lambda: _NOON + timedelta(minutes=10),
    )

    (kept,) = _kept(tmp_path)
    assert kept.with_suffix(".screen.txt").read_text(encoding="utf-8") == (
        "600 s after the stop\nno screen: too late\n"
    )
    assert pane.captures == 0


async def test_a_pane_that_is_gone_or_not_grok_is_never_kept(tmp_path: Path) -> None:
    gone = Pane(_limited("signed_in_draft_100.txt"), listed=False)
    claude = Pane(_limited("signed_in_draft_100.txt"), "claude")

    for pane in (gone, claude):
        assert await _terminal(pane).limit_evidence_screen(pane.session_id) is None
    assert claude.captures == 0


async def test_a_wide_pane_s_sidebar_is_not_kept() -> None:
    pane = Pane((_FIXTURES / "wide_idle_183.txt").read_text(encoding="utf-8"))

    kept = await _terminal(pane).limit_evidence_screen(pane.session_id)

    assert kept is not None and "session" not in kept.lower() and "◇" not in kept


@pytest.mark.parametrize(
    ("said", "kept_as"),
    [
        ("Limit hit in 2026/12/acme today", "Limit hit in <path> today"),
        ("Limit resets 2026/12/24. Try again", "Limit resets 2026/12/24. Try again"),
        ("Limit resets 12/24", "Limit resets 12/24"),
    ],
)
def test_a_folder_that_starts_like_a_date_is_still_a_path(
    tmp_path: Path, said: str, kept_as: str
) -> None:
    _report(tmp_path, _payload(lastAssistantMessage=said))

    (kept,) = _kept(tmp_path)
    assert kept_as in kept.read_text(encoding="utf-8")
