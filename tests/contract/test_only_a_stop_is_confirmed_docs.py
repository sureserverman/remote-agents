"""The documents say what the product does: only a force stop asks before it acts (DEC-169).

The code lost its questions in the one-press change; a sentence that still tells the owner a
Fresh session, a Reconnect, a Remote Control toggle, a limits switch, a pairing action, an
internet exposure or a schedule delete "confirms" or "asks first" describes a product that no
longer exists. This reads the four documents an owner follows -- the README, the runbook and
the two workflow files the change touched -- sentence by sentence.

What may still ask, and so may still be said to: the force stop, a form's own last step, the
quit key and the installer's prompt. A sentence about one of those names no changed subject,
so the rule below is about the changed subjects only. "Confirm" in the operator's sense -- a
checklist step telling the owner to verify something -- is not the product asking, and a
sentence saying a flow does *not* ask, or describing what a button an older bot sent does, is
the rule being stated rather than broken.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
DOCS = (
    "README.md",
    "docs/operator-runbook.md",
    "docs/workflows/session-continuation.md",
    "docs/workflows/opencode-control.md",
)

#: The product asking: a confirmation, a confirmed action, or asking first.
_ASKS = re.compile(
    r"\b(confirm(s|ed|ation|ations)?|asks? (first|before)|first asks|says so first)\b",
    re.IGNORECASE,
)

#: The flows DEC-169 took the question out of, as the documents name them.
_CHANGED = re.compile(
    r"\bFresh\b|\bReconnect\b|Remote Control|\blimits (switch|source)|OpenCode limits|"
    r"Cursor limits|usage-api|\bpair(ing|ed)?\b|/pair|Expose and pair|\bexposure\b|"
    r"\bschedule\b|\bDelete\b|\btoggle\b|\blink\b|\broute\b|\brevok\w*",
)

#: A sentence stating the rule, or about something else that happens to share a word.
_NOT_ASKING = re.compile(
    r"no confirmation|without (a |any )?(confirmation|question)|asks nothing|"
    r"(never|not|n't) asks?\b|no question|one press|on (its|the) press|"
    r"older bot|confirmed (mode|typed|by)|cannot be confirmed|claims a confirmation|"
    r"confirmed force stop|force stop[^.]*after confirmation|"
    r"(^|\band |\bthen |\bto )confirm (that |it |the |a |one |`)|^confirm\b",
    re.IGNORECASE,
)


def _sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text)
    return re.split(r"(?<=[.!?])\s+(?=[A-Z`*(\[|-])|\s\|\s|\s-\s\*\*|\s\d+\.\s", flat)


def _asking_on_a_changed_flow(text: str) -> list[str]:
    return [
        sentence.strip()
        for sentence in _sentences(text)
        if _ASKS.search(sentence)
        and _CHANGED.search(sentence)
        and not _NOT_ASKING.search(sentence.strip())
    ]


@pytest.mark.parametrize("name", DOCS)
def test_no_document_says_a_changed_flow_asks(name: str) -> None:
    found = _asking_on_a_changed_flow((_ROOT / name).read_text(encoding="utf-8"))
    assert not found, "\n\n".join(found)


def test_the_scan_catches_the_sentences_the_change_made_false() -> None:
    """A scanner that reads nothing passes everything. These are sentences the documents
    carried before the change; each must be caught."""
    old = (
        "Internet exposure (Expose and pair) is a separate operation with its own "
        "confirmation each time. Stopping the shared service does not revoke a paired client: "
        "route disablement and client revocation are separate confirmed actions. Claude "
        "Remote Control appears only on a running Claude pane as one row whose confirmation "
        "names the direction the pane read implies. Set it to `usage-api` (Settings on "
        "either surface asks first) and the service reads the token. Both surfaces confirm "
        "the toggle. It first asks, because a paired client can see every OpenCode session."
    )
    assert len(_asking_on_a_changed_flow(old)) == 6, _asking_on_a_changed_flow(old)
    allowed = (
        "Force stop the same target after confirmation. Press `d` on its row and confirm the "
        "detail opens; every Remote Control affordance is here. Both act on one press, with "
        "no confirmation (DEC-169)."
    )
    assert _asking_on_a_changed_flow(allowed) == []


#: Where each changed flow's consequence is now shown, as the README states it.
_WHERE_SHOWN = {
    "limits": "says what a press sets",
    "host": "says what each direction costs",
    "pairing": "each action's consequence is on the list",
    "schedule": "names the schedule it deletes",
}


@pytest.mark.parametrize("flow", sorted(_WHERE_SHOWN))
def test_the_readme_says_where_each_changed_flow_shows_its_consequence(flow: str) -> None:
    readme = " ".join((_ROOT / "README.md").read_text(encoding="utf-8").split())
    assert _WHERE_SHOWN[flow] in readme, flow
