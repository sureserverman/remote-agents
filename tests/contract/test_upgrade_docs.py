"""The documents say what an upgrade does to the running service: it restarts it (BL-104).

Until 0.48.0 `remote-agents upgrade` re-registered the daemon and said the running service "picks
up the new code" while the old process kept serving; an operator who believed the sentence
skipped the restart. Re-onboarding now restarts a running service and proves the new process
(DEC-102), so the documents describe that -- and none of them may still tell the operator to
restart by hand after an upgrade, or promise a pickup nothing performs.

Dated records (`docs/acceptance-*`, `docs/drill-*`) are history and are not swept.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _current_documents() -> list[Path]:
    documents = [_ROOT / "README.md", *sorted((_ROOT / "docs").glob("*.md"))]
    return [path for path in documents if not path.name.startswith(("acceptance-", "drill-"))]


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    rest = text[start + len(heading) :]
    end = re.search(r"^#{1,3} ", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def test_the_upgrade_sections_say_the_running_service_is_restarted() -> None:
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    runbook = (_ROOT / "docs" / "operator-runbook.md").read_text(encoding="utf-8")

    for name, section in (
        ("README upgrade", readme[readme.index("remote-agents upgrade            #") :][:1500]),
        ("runbook § Upgrading", _section(runbook, "### Upgrading (DEC-057)")),
    ):
        assert "restart" in section, f"{name} does not say the service is restarted"
        assert "restarted: pid" in section, f"{name} does not show what a proved restart prints"


_STALE = re.compile(
    r"picks up the new code|restart[^.]{0,40}(by hand|manually)[^.]{0,40}after[^.]{0,20}upgrad"
    r"|before you restart the service",
    re.IGNORECASE,
)


def _stale_passages(text: str) -> list[int]:
    """The line each stale phrasing starts on, read across line wraps and blockquote markers.

    Prose wraps at a fixed width, so a sentence can split anywhere -- a line-by-line match only
    catches the ones that happened not to. The text is folded to one line with a map back to where
    each piece began. Folding can also join the end of one bullet to the start of the next; that
    errs towards a false failure, never a false pass, so narrow the fold rather than the patterns.
    """
    folded, starts = [], []
    for number, line in enumerate(text.splitlines(), 1):
        piece = re.sub(r"^\s*(?:>\s*)?", "", line).strip()
        starts.append((sum(len(part) + 1 for part in folded), number))
        folded.append(piece)
    joined = " ".join(folded)
    return [
        max(number for offset, number in starts if offset <= match.start())
        for match in _STALE.finditer(joined)
    ]


def test_no_current_document_leaves_the_restart_to_the_operator_after_an_upgrade() -> None:
    offenders = [
        f"{path.relative_to(_ROOT)}:{number}"
        for path in _current_documents()
        for number in _stale_passages(path.read_text(encoding="utf-8"))
    ]

    assert offenders == [], offenders


def test_a_stale_phrase_split_by_a_line_wrap_is_still_found() -> None:
    """The mutant for the sweep itself: what a line-by-line match missed."""
    wrapped = "Intro line.\n\nThen re-run onboarding so the daemon picks up\n> the new code.\n"

    assert _stale_passages(wrapped) == [3]
    assert _stale_passages("Nothing stale here.\n") == []


#: The oldest version an upgrade starts from and a rollback goes to (DEC-185).
_FLOOR = 80

_ROLLBACK = re.compile(
    r"roll(?:ing|s|ed)?[ -]?back\b[^0-9]{0,80}\b0\.(\d+)\.\d+"
    r"(?:[^0-9]{1,20}\b0\.(\d+)\.\d+)?",
    re.IGNORECASE,
)
_FROM = re.compile(
    r"upgrading from 0\.(\d+)\.\d+|before you run `upgrade` to 0\.(\d+)\.\d+", re.IGNORECASE
)
_PAST_THE_FLOOR = re.compile(rf"(?:below|before) 0\.{_FLOOR}\.0", re.IGNORECASE)


def _below_the_floor(text: str) -> list[str]:
    """Each passage that takes the reader to a version below the floor, or from one."""
    joined = " ".join(re.sub(r"^\s*(?:>\s*)?", "", line).strip() for line in text.splitlines())
    versions = [match for pattern in (_ROLLBACK, _FROM) for match in pattern.finditer(joined)]
    return [
        match.group(0)
        for match in versions
        if min(int(minor) for minor in match.groups() if minor) < _FLOOR
    ] + [match.group(0) for match in _PAST_THE_FLOOR.finditer(joined)]


def test_the_runbook_states_the_floor_once_and_no_document_goes_below_it() -> None:
    runbook = (_ROOT / "docs" / "operator-runbook.md").read_text(encoding="utf-8")
    assert runbook.count("0.80.0 is the oldest version") == 1

    offenders = [
        f"{path.relative_to(_ROOT)}: {passage}"
        for path in _current_documents()
        for passage in _below_the_floor(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], offenders


def test_a_rollback_below_the_floor_is_found_however_it_is_worded() -> None:
    """The mutants for the sweep above, wrapped as the runbook wraps them."""
    for passage in (
        "**Rolling back below\n0.49.0: remove the hooks first**",
        "Rolling back to 0.58.0 or earlier needs the table deleted",
        "- **Rollback.** A build from before 0.58.0 never reads it",
        "Going\nbelow 0.80.0 from 0.81.0, remove the plugin first",
        "### Upgrading from 0.41.0: what each old key became",
        "Rolling back 0.81.0 to\n0.48.0: restart the service by hand",
    ):
        assert _below_the_floor(passage), passage
    assert _below_the_floor("**Rolling back below 0.84.0:** finish the sessions") == []
    assert _below_the_floor("Rolling back 0.81.0 to 0.80.0: take the plugin out") == []


def test_a_release_waits_for_one_ci_run_on_its_branch_and_cites_it() -> None:
    """A push to `main` and a tag start no run, so the runbook may send nobody to wait for one."""
    runbook = (_ROOT / "docs" / "operator-runbook.md").read_text(encoding="utf-8")
    steps = " ".join(_section(runbook, "### Cutting a release").split())

    in_order = [
        "git push origin <branch>",
        "gh workflow run ci.yml --ref <branch>",
        "Wait for that run",
        "git merge --ff-only",
        "git push origin main",
        "gh run list --commit",
        "git push origin vX.Y.Z",
    ]
    places = [steps.find(step) for step in in_order]
    assert -1 not in places and places == sorted(places), dict(zip(in_order, places, strict=True))
    assert "-f macos=true" in steps
    assert steps.lower().count("wait for") == 1, "a release waits for one run only"
