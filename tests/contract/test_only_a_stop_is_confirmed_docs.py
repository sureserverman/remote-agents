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
#: Every document that describes the product as it is now. The dated acceptance records and
#: evidence under docs/ describe what was true on their date and are left as written.
DOCS = (
    "README.md",
    "docs/architecture.md",
    "docs/database-recovery.md",
    "docs/drill-service-restart-session-survival.md",
    "docs/operator-runbook.md",
    "docs/profile-compatibility.md",
    "docs/workflows/README.md",
    "docs/workflows/session-continuation.md",
    "docs/workflows/opencode-control.md",
)

#: The product asking: a confirmation, a confirmed action, asking first, or a step of its own
#: before anything is issued.
_ASKS = re.compile(
    r"\b(confirm(s|ed|ation|ations)?|asks? (first|before)|first asks|says so first|"
    r"steps? of (its|their) own)\b",
    re.IGNORECASE,
)

#: The flows DEC-169 took the question out of, as the documents name them.
_CHANGED = re.compile(
    r"\bfresh\b|\breconnect|remote control|\blimits (switch|source|row)|opencode limits|"
    r"cursor limits|usage-api|\bpair(ing|ed|s)?\b|/pair|expose and pair|\bexposure\b|"
    r"\bschedules?\b|\bdelete\b|\btoggle\b|\blink\b|\broute\b|\brevok\w*|\bF6\b",
    re.IGNORECASE,
)

#: Phrases that state the rule, or use "confirm" in another sense. Each is struck out of the
#: sentence on its own, never the sentence with it: what is left is still read.
_STRUCK = re.compile(
    r"`[^`]*`|"
    r"no confirmation|without (a |any )?(confirmation|question)|asks nothing|"
    r"(never|not|n't) asks?\b|no question|"
    r"confirmed force stop|(a |the )?force stop[^.;]*?(after confirmation|asks( first)?|"
    r"confirms|step of its own)|F9 still (asks|confirms)|"
    r"confirmed (mode|typed|by|reading)|cannot be confirmed|claims a confirmation|"
    r"provider's own confirmation|asks before it (writes|pastes)|"
    r"Confirmation and invariants:|"
    r"\b(and|then|to) confirm\b|"
    r"\bconfirm (?=(that|the|a|it|one|its)\b[^.;]*\b(opens|comes up|is|are|fell|slides?|"
    r"vanish\w*|draws|holds|appears)\b)",
    re.IGNORECASE,
)


def _blocks(text: str) -> list[list[str]]:
    """Paragraphs and table cells, each as its sentences."""
    blocks = []
    for paragraph in re.split(r"\n\s*\n", text):
        for cell in re.split(r"\s\|\s|^\||\|$", " ".join(paragraph.split())):
            sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z`*(\[])|\s-\s\*\*|\s\d+\.\s", cell)
            blocks.append([sentence.strip() for sentence in sentences if sentence.strip()])
    return blocks


def _asking_on_a_changed_flow(text: str) -> list[str]:
    """Each sentence that, with its rule-stating phrases struck, still says something asks,
    about a changed flow named in it or in the sentence before it."""
    found = []
    for sentences in _blocks(text):
        for index, sentence in enumerate(sentences):
            if not _ASKS.search(_STRUCK.sub(" ", sentence)):
                continue
            window = " ".join(sentences[max(0, index - 1) : index + 1])
            if _CHANGED.search(_STRUCK.sub(" ", window)):
                found.append(sentence)
    return found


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
    # Sentences a reviewer showed the first version of this scan passed: a second claim
    # beside an allowed one, a "Confirm" opening a table cell, "a step of their own", and a
    # stale clause in a sentence that also states the rule.
    passed_before = (
        "| F6 | Open a fresh session in the displayed agent's folder. Confirm the named source "
        "and folder. |\n\n"
        "Claude Remote Control appears only on a running Claude pane as one row. It and Force "
        "stop each move to a step of their own before anything is issued.\n\n"
        "Lifecycle actions include a confirmed force stop and confirmed Remote Control "
        "changes.\n\n"
        "Fresh asks first, then acts on one press."
    )
    assert len(_asking_on_a_changed_flow(passed_before)) == 4, _asking_on_a_changed_flow(
        passed_before
    )
    allowed = (
        "Force stop the same target after confirmation. Press `d` on its row and confirm the "
        "detail opens; every Remote Control affordance is here. Both act on one press, with "
        "no confirmation (DEC-169). A paired client's `pair.stop.confirm` button acts. "
        "Only Force stop moves to a step of its own, with Cancel first."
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
