"""What a descriptor declares about the folder-trust question its agent asks.

A `trust_dialog` is a capability like any other — `None` is a real answer (DEC-009): opencode
raises no such dialog, and declaring one for it would put a Trust button on a session whose
pane has no question on it, which then sends arrow keys into a live agent's prompt.

**The contract that earns this file is the cross-check, not the presence check.** `codex` and
`cursor-agent` draw the sentence *"Do you trust the contents of this directory?"* **verbatim**
— measured, both captures are in `fixtures/trust_dialogs/` and in
`docs/acceptance-2026-09-09-trust-dialogs.md`. So a dialog identified by its question is a
dialog that matches the wrong agent, and the confirming keypress is then computed from a row
layout that is not on screen: for codex the cursor rests on the affirmative and for claude on
the negative, so answering one with the other's arithmetic presses exactly the wrong option.
Every `identifies_by` is therefore checked against **every other agent's real capture**, not
merely against its siblings' declarations.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from kit import drive_or_skip
from trust_captures import capture, measured_profiles

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.trust import (
    classify_trust_capture,
    plan_trust_keys,
    trust_cursor_on,
)
from remote_agents.domain.trust import TrustState
from remote_agents.ports.provider_descriptor import TrustDialog

PI_PANES = Path(__file__).parents[1] / "fixtures" / "panes" / "pi"
AGY_PANES = PI_PANES.with_name("agy")

#: The recorded captures, by the profile they were taken from. Real panes, 120x40, each agent
#: launched into a directory it had never been asked about (Task 1.1). Read through
#: `tests/support` because the unit suite drives its key arithmetic over the same bytes.
_CAPTURES = {profile: capture(profile) for profile in measured_profiles()}


def _dialogs() -> dict[str, object]:
    return {
        str(descriptor.profile_id): descriptor.trust_dialog for descriptor in provider_descriptors()
    }


def test_the_captures_this_contract_reads_are_the_ones_that_were_measured() -> None:
    """The fixtures are the evidence; a contract read against an empty directory proves nothing.

    Named first because every assertion below is vacuous without it: `glob` returning nothing
    makes each cross-check a loop over zero captures, which passes.
    """
    assert set(_CAPTURES) >= {"codex", "cursor-agent", "opencode", "claude", "pi", "agy"}, sorted(
        _CAPTURES
    )
    # codex 0.153.4-0.155.1 asked cursor-agent's question word for word; 0.158.0 asks its own
    # (acceptance 2026-09-09 § 9). The premise stands for any two agents that ever share one,
    # which is why every identifier is still checked against every other capture below.
    shared = "Do you trust the contents of this directory?"
    assert shared in _CAPTURES["cursor-agent"] and shared not in _CAPTURES["codex"], (
        "the question codex used to share with cursor-agent is back on codex's screen, or gone "
        "from cursor-agent's — re-read the acceptance document before relaxing anything"
    )


def test_every_descriptor_declares_a_complete_trust_dialog_or_none(descriptor) -> None:
    """Half a dialog is worse than none: it would classify a pane and then misread its rows.

    Through `drive_or_skip`, which is the kit's rule and not a preference: a contract test
    never writes its own `if x is None` branch, it asks the requirements table. A provider that
    declares no dialog skips here **by name**, visible in `pytest -rs`, and the None-ness itself
    is already asserted against the registry by `test_requirements_match_registry.py`. Writing
    the branch inline instead is what made this file's first version leave the kit's skip budget
    saying 9 while the run reported 8.
    """
    dialog = drive_or_skip(descriptor, "trust_dialog")
    for field in ("question", "affirmative", "negative", "identifies_by"):
        assert getattr(dialog, field).strip(), f"{descriptor.profile_id}.{field} is empty"
    if dialog.answer_keys:
        assert len(dialog.answer_keys) == 2 and all(dialog.answer_keys), descriptor.profile_id
        if not dialog.whole_rows:
            assert not dialog.cursor, "a dialog answered by its letters has no row to read"
            return
    assert len(dialog.cursor) == 1, (
        f"{descriptor.profile_id}'s cursor is {dialog.cursor!r}; the parser looks for one "
        "character on a row, and a longer marker would not be found inside a boxed dialog"
    )


def test_an_identifier_is_a_marker_of_its_own_and_not_a_restatement(descriptor) -> None:
    """Three markers must be three strings, or the guard is two wearing a third's name.

    `classify_trust_capture` requires the identifier, the question and the affirmative
    together, on the argument that any one of them appears in ordinary agent output the moment
    somebody discusses this feature. That argument collapses if the identifier *is* the
    affirmative: a screen carrying the question and the answer — a file of this project's own
    fixtures, displayed in a pane — then satisfies all three at once, and two of the three
    providers were declared that way until the Stage 1 adversarial pass pointed at it.

    Nothing here can make a wording unspoofable; what it can do is require that a screen carry
    three independent strings rather than two.
    """
    dialog = drive_or_skip(descriptor, "trust_dialog")

    assert dialog.identifies_by not in (dialog.affirmative, dialog.negative, dialog.question), (
        f"{descriptor.profile_id} identifies its dialog by one of its own answers, so the "
        "classifier's third marker is not a third marker at all"
    )


def _pi() -> TrustDialog:
    dialog = _dialogs()["pi"]
    assert isinstance(dialog, TrustDialog)
    return dialog


PI_ASKS = [_CAPTURES["pi"], (PI_PANES / "dialog_trust_50.txt").read_text(encoding="utf-8")]


@pytest.mark.parametrize("screen", PI_ASKS, ids=["100", "50"])
def test_pi_s_question_is_answered_by_its_two_keys(screen: str) -> None:
    assert classify_trust_capture(screen, _pi()) is TrustState.AWAITING
    assert plan_trust_keys(screen, _pi()) == ("Enter",)
    assert plan_trust_keys(screen, _pi(), accept=False) == ("Escape",)


@pytest.mark.parametrize("screen", PI_ASKS, ids=["100", "50"])
@pytest.mark.parametrize(
    "row",
    ["Trust parent folder", "Trust (this session only)", "Do not trust", "Do not trust (this"],
)
def test_enter_never_takes_another_row_of_pi_s(screen: str, row: str) -> None:
    """`Enter` takes whatever row is marked, and each of Pi's five saves something else."""
    moved = screen.replace(" → Trust\n", "   Trust\n").replace(f"   {row}", f" → {row}", 1)
    assert moved.count("→") == 1 and moved != screen

    assert classify_trust_capture(moved, _pi()) is TrustState.AWAITING
    assert plan_trust_keys(moved, _pi()) is None
    assert not trust_cursor_on(moved, _pi())
    assert plan_trust_keys(moved, _pi(), accept=False) == ("Escape",)


@pytest.mark.parametrize("screen", PI_ASKS, ids=["100", "50"])
def test_no_mark_or_two_marks_take_no_enter(screen: str) -> None:
    none = screen.replace(" → Trust\n", "   Trust\n")
    two = screen.replace("   Do not trust\n", " → Do not trust\n")
    for shown in (none, two):
        assert shown != screen and plan_trust_keys(shown, _pi()) is None


def test_a_screen_that_quotes_pi_s_words_is_not_its_question() -> None:
    quoted = (
        " Trust project folder? This allows pi to load .pi settings, so I pressed Trust and not\n"
        " Trust parent folder. Do not trust was the fourth.\n"
    )
    ran = (PI_PANES / "dialog_trust_command.txt").read_text(encoding="utf-8")
    after = (PI_PANES / "idle_after_trust.txt").read_text(encoding="utf-8")
    for shown in (quoted, ran, after):
        assert classify_trust_capture(shown, _pi()) is TrustState.UNKNOWN
        assert plan_trust_keys(shown, _pi(), accept=False) is None


def test_a_conversation_that_shows_pi_s_whole_question_is_not_asking() -> None:
    """A "no" to a session read as asking would end it, and this repository holds the question."""
    working = (PI_PANES / "idle.txt").read_text(encoding="utf-8")
    shown = f"{PI_ASKS[0].rstrip()}\n{working.lstrip()}"
    assert classify_trust_capture(shown, _pi()) is TrustState.UNKNOWN


def _agy() -> TrustDialog:
    dialog = _dialogs()["agy"]
    assert isinstance(dialog, TrustDialog)
    return dialog


#: At 39 columns the question is on two rows, and at 24 its first answer is as well.
AGY_ASKS = [
    _CAPTURES["agy"],
    *(
        (AGY_PANES / f"dialog_trust_{width}.txt").read_text(encoding="utf-8")
        for width in (50, 39, 24)
    ),
]


@pytest.mark.parametrize("screen", AGY_ASKS, ids=["100", "50", "39", "24"])
def test_antigravity_s_question_is_answered_from_the_row_its_mark_is_on(screen: str) -> None:
    assert classify_trust_capture(screen, _agy()) is TrustState.AWAITING
    assert plan_trust_keys(screen, _agy()) == ("Enter",)
    assert plan_trust_keys(screen, _agy(), accept=False) == ("Down", "Enter")

    moved = screen.replace("> Yes,", "  Yes,").replace("  No, exit", "> No, exit")
    assert moved.count(">") == 1 and moved != screen
    assert plan_trust_keys(moved, _agy()) == ("Up", "Enter")
    assert plan_trust_keys(moved, _agy(), accept=False) == ("Enter",)


def test_a_screen_that_shows_antigravity_s_question_in_words_is_not_asking() -> None:
    """In the transcript every row is indented."""
    asked = "\n".join(f"  {row}" for row in _CAPTURES["agy"].rstrip().splitlines()[:-1])
    for under in ("idle_after_turn", "draft", "busy", "menu_arguments"):
        shown = (AGY_PANES / f"{under}.txt").read_text(encoding="utf-8")
        screen = f"{asked}\n{shown[shown.index('─' * 100) :]}"
        assert classify_trust_capture(screen, _agy()) is TrustState.UNKNOWN, under
        assert plan_trust_keys(screen, _agy(), accept=False) is None


@pytest.mark.parametrize("asked", AGY_ASKS, ids=["100", "50", "39", "24"])
@pytest.mark.parametrize(
    "under",
    ["command_card", "command_card_50", "edit_card_50", "question_card", "dialog_diff"]
    + ["idle", "draft", "busy", "subagent_card", "shell_mode"],
)
def test_antigravity_s_question_with_anything_under_it_is_not_asking(
    asked: str, under: str
) -> None:
    """The further lines of a command start at the left edge, so a card can hold the question as it
    is drawn, and `Enter` there runs the command."""
    shown = (AGY_PANES / f"{under}.txt").read_text(encoding="utf-8")
    rows = shown.splitlines()
    # From the box or a card's first answer down; a page has neither, and stands whole.
    marked = [at for at, row in enumerate(rows) if row.startswith(("─" * 40, "> "))]
    screen = "\n".join([asked.rstrip(), *rows[marked[-1] if marked else 0 :]])
    assert classify_trust_capture(asked, _agy()) is TrustState.AWAITING
    assert classify_trust_capture(screen, _agy()) is TrustState.UNKNOWN
    for accept in (True, False):
        assert plan_trust_keys(screen, _agy(), accept=accept) is None


@pytest.mark.parametrize("asked", AGY_ASKS, ids=["100", "50", "39", "24"])
def test_antigravity_s_question_without_its_answers_takes_no_key(asked: str) -> None:
    """As a pane too short for it draws it: the top stays."""
    rows = asked.rstrip().splitlines()
    first_answer = next(at for at, row in enumerate(rows) if row.startswith("> "))
    for shown in range(1, first_answer + 2):
        screen = "\n".join(rows[:shown])
        assert classify_trust_capture(screen, _agy()) is TrustState.UNKNOWN
        for accept in (True, False):
            assert plan_trust_keys(screen, _agy(), accept=accept) is None


def test_no_two_providers_identify_themselves_by_the_same_string() -> None:
    declared = [(profile, dialog.identifies_by) for profile, dialog in _dialogs().items() if dialog]
    identifiers = [identifier for _, identifier in declared]
    assert len(set(identifiers)) == len(identifiers), (
        f"two providers claim the same dialog: {declared}. One agent's parser would then "
        "answer the other's question with the wrong row arithmetic."
    )


@pytest.mark.parametrize("profile", sorted(_CAPTURES))
def test_each_identifier_appears_in_its_own_capture_and_in_no_others(profile: str) -> None:
    """The measured cross-check — every declaration against every real capture.

    `claude` is the one profile whose *own* capture cannot carry its identifier: this host sets
    `permissions.defaultMode: "auto"` and Claude Code 2.1.266 raises no dialog at all, so its
    strings are carried from 2.1.263 (acceptance document §5). The half that can be measured
    still is, and is the half that matters: its identifier must appear in nobody else's.
    """
    capture = _CAPTURES[profile]
    for other, dialog in _dialogs().items():
        if dialog is None or other == profile:
            continue
        assert dialog.identifies_by not in capture, (
            f"{other}'s dialog identifier {dialog.identifies_by!r} appears in {profile}'s real "
            f"capture, so {other}'s row arithmetic would be applied to {profile}'s screen"
        )
    own = _dialogs().get(profile)
    if own is not None and profile in {"codex", "cursor-agent", "pi", "agy"}:
        assert own.identifies_by in capture, (
            f"{profile} declares {own.identifies_by!r}, which is not in the capture that was "
            "measured from it — the dialog would never be recognised at all"
        )


@pytest.mark.parametrize("selected", (1, 2, 3))
def test_codex_hook_review_requires_the_whole_native_screen(selected):
    from pathlib import Path

    from remote_agents.adapters.agents.codex import descriptor

    path = Path(__file__).parents[1] / "fixtures/panes/codex/dialog_hooks_review_0171.txt"
    menu = path.read_text().replace("› 1.", "  1.").replace(f"  {selected}.", f"› {selected}.")
    read = descriptor().composer.hook_review.menu
    assert read(menu) == (4, selected)
    for lookalike in (
        "transcript\n" + menu,
        menu + "› Send a message",
        menu.replace("esc skip", "esc back"),
        menu.replace("2. Trust all and continue", "2. Continue"),
    ):
        assert read(lookalike) is None


def test_current_hook_keys_and_hashes_detect_same_count_edits_and_partial_results(tmp_path):
    from remote_agents.adapters.agents.codex.hook_review import current_set

    row = {
        "key": "source:0:0",
        "enabled": True,
        "trustStatus": "untrusted",
        "currentHash": "sha256:" + "1" * 64,
    }
    entry = {"cwd": str(tmp_path), "errors": [], "warnings": [], "hooks": [row]}
    result = {"data": [entry]}
    first = current_set(result, tmp_path, 1)
    assert first
    row["currentHash"] = "sha256:" + "2" * 64
    assert current_set(result, tmp_path, 1) not in (None, first)
    entry["warnings"].append("incomplete")
    assert current_set(result, tmp_path, 1) is None


def test_codex_0174_plugin_hook_hashes_are_read(tmp_path):
    """A live 0.174.0 `hooks/list` (2026-12-06): a plugin hook's hash names the hook and the
    plugin, `sha256:<hook>/sha256:<plugin>`. Unread, the bot could answer no review at all."""
    from remote_agents.adapters.agents.codex.hook_review import current_set

    plugin = "sha256:" + "7" * 64
    rows = [
        {
            "key": "/home/owner/.codex/hooks.json:stop:1:0",
            "enabled": True,
            "trustStatus": "trusted",
            "currentHash": "sha256:" + "c" * 64,
        },
        *(
            {
                "key": f"planning@staged-planning:hooks/hooks.json:{event}:0:0",
                "enabled": True,
                "trustStatus": "modified",
                "currentHash": f"sha256:{digit * 64}/{plugin}",
            }
            for event, digit in (("pre_tool_use", "e"), ("stop", "f"))
        ),
    ]
    result = {"data": [{"cwd": str(tmp_path), "errors": [], "warnings": [], "hooks": rows}]}
    first = current_set(result, tmp_path, 2)
    assert first
    rows[1]["currentHash"] = f"sha256:{'e' * 64}/sha256:{'8' * 64}"
    assert current_set(result, tmp_path, 2) not in (None, first)
    for malformed in (f"sha256:{'e' * 64}/", f"sha256:{'e' * 64}/sha256:{'8' * 63}"):
        rows[1]["currentHash"] = malformed
        assert current_set(result, tmp_path, 2) is None
    for row in rows[1:]:
        row["trustStatus"] = "trusted"
    assert current_set(result, tmp_path, 0)
