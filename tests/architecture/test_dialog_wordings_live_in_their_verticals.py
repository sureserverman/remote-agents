"""No agent's dialog wording is a string constant outside that agent's own package.

DEC-070's claim, for the values this plan moved: a provider-discriminating token belongs to the
provider's vertical, so a fifth agent becomes answerable by editing its own package and nothing
else. The wordings used to be module constants in `adapters/tmux/trust.py`, which is exactly why
only Claude could be answered — there was nowhere for a second agent's dialog to be declared.

**Derived from what the verticals declare, not from a list of words.** A hard-coded word list
would be a second copy of the very thing this asserts is single-copy, and it would go stale the
first time a vendor reworded a dialog. This reads today's declarations and looks for them.

**Written as an AST check because the gate check it replaces was a `grep`, and greps read
prose.** `! grep -rn 'Yes, I trust this folder\\|No, exit\\|...' src/` matches five docstrings and
comments that *discuss* the dialogs — including the paragraph explaining why a bare Enter into
Claude's 2.1.263 layout answers "No, exit" — and reports a defect that is not one. That is the
third check of this shape in this master to fail on prose; the other two are now tests too.
"""

from __future__ import annotations

import ast
import pathlib

_SOURCE = pathlib.Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_VERTICALS = "adapters/agents/"

#: **No module outside the verticals is exempt.** `adapters/tmux/profiles.py` was, while its
#: readiness blockers spelled codex's question and cursor-agent's heading. BL-052 closed that by
#: retiring dialog wordings as blockers: every dialog is recognised by the classifier from the
#: declaration composition hands the terminal, and `profiles.py` keeps only claude's pre-trust
#: line, which is no dialog's wording.


#: The label of the bot's own button, which is older than the row of Pi's that is this one word.
_OWN_WORDS = {"adapters/telegram/sessions.py": {"Trust"}}


def _declared_wordings() -> dict[str, set[str]]:
    """Every string a vertical declares about its own dialog, by profile."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    wordings: dict[str, set[str]] = {}
    for descriptor in provider_descriptors():
        dialog = descriptor.trust_dialog
        if dialog is not None:
            wordings.setdefault(str(descriptor.profile_id), set()).update(
                {dialog.question, dialog.affirmative, dialog.negative, dialog.identifies_by}
            )
        # A dialog only the owner may answer, and what the surfaces call it (BL-146): the
        # shared sentence is `session_views.owner_dialog_line`, the dialog's name is not.
        owner = descriptor.composer.owner_dialogs if descriptor.composer is not None else ()
        for found in owner:
            wordings.setdefault(str(descriptor.profile_id), set()).update(
                {found.marker, found.names}
            )
    return wordings


def _string_constants(path: pathlib.Path) -> set[str]:
    """String *values* in one module, with docstrings excluded."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef | ast.ClassDef | ast.Module)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings
    }


def test_no_dialog_wording_is_spelled_outside_the_vertical_that_declares_it() -> None:
    wordings = _declared_wordings()
    assert wordings, "no vertical declares a dialog; this check would pass vacuously"

    offenders = []
    for path in _SOURCE.rglob("*.py"):
        relative = str(path.relative_to(_SOURCE))
        if relative.startswith(_VERTICALS):
            continue
        constants = _string_constants(path)
        for profile, strings in wordings.items():
            for wording in (strings & constants) - _OWN_WORDS.get(relative, set()):
                offenders.append(f"{relative}: {profile}'s {wording!r}")

    assert offenders == [], (
        "an agent's dialog wording is a string constant outside its own vertical, so a fifth "
        "provider could not be made answerable by editing only its own package (DEC-070):\n"
        + "\n".join(offenders)
    )


def test_the_parser_holds_no_agent_specific_string_of_its_own() -> None:
    """The narrower half, on the module this plan emptied — and where a relapse would start.

    `classify_trust_capture` and `plan_trust_keys` take the dialog they read. A constant
    creeping back here is how the module became Claude-only the first time: it reads perfectly
    well, every Claude test stays green, and the second agent quietly stops being answered.
    """
    constants = _string_constants(_SOURCE / "adapters" / "tmux" / "trust.py")
    declared = {wording for strings in _declared_wordings().values() for wording in strings}

    assert not (constants & declared), (
        f"the trust parser spells an agent's own dialog again: {sorted(constants & declared)}"
    )


def test_every_owner_dialog_is_also_a_dialog_the_relay_refuses() -> None:
    """Named apart for the surfaces, and still never typed into (BL-146, DEC-099)."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    declared = 0
    for descriptor in provider_descriptors():
        composer = descriptor.composer
        for found in composer.owner_dialogs if composer is not None else ():
            declared += 1
            # A plain dialog pattern is part of the owner marker, so whatever the surfaces name
            # as an owner dialog the relay also refuses to type into.
            assert any(pattern in found.marker for pattern in composer.dialogs), (
                descriptor.profile_id,
                found.marker,
            )
            assert found.names.strip() == found.names and found.names, descriptor.profile_id
    assert declared, "no vertical declares an owner dialog; this check would pass vacuously"
