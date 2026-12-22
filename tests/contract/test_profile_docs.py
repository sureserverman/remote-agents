"""The public compatibility record must cover every closed profile and safe recovery path."""

import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.profiles import _PRIVATE_SESSIONS, _READINESS_MARKERS
from remote_agents.domain.profiles import ProfileDefinition, closed_profiles

_KEY_NAMES = {"Enter": "Enter", "C-c": "Ctrl-C", "C-d": "Ctrl-D"}
_COUNT_WORDS = {3: "three", 4: "four", 5: "five", 6: "six"}


def test_compatibility_document_covers_the_closed_profile_catalogue() -> None:
    document = Path("docs/profile-compatibility.md").read_text(encoding="utf-8")

    for profile in closed_profiles():
        profile_id = str(profile.profile_id)
        assert f"`{profile_id}`" in document
        assert "Availability/auth/trust" in document
        assert "Readiness evidence" in document
        assert "Fixed graceful exit" in document
    assert "tmux -L remote-agents" in document
    assert "ra-<uuid>:" in document
    assert "tmux kill-session" not in document


def test_the_compatibility_document_states_the_four_codex_remote_control_facts() -> None:
    """Four sentences an operator acts on, each asserted by its load-bearing phrase.

    Not a check that a section exists: a heading with the wrong contents under it would pass
    that. These are the four things that, if the document got them wrong, would lead an owner
    to do something they cannot undo -- run the destructive verb, toggle under a session
    still starting, expect a code they can read twice, or read "no daemon" as "off".
    """
    document = Path("docs/profile-compatibility.md").read_text(encoding="utf-8")

    # 1. The subject is the machine, not a pane.
    assert "property of this machine, not of a pane" in document
    # 2. Which verb each direction runs, and the one that is never run.
    assert "disable-remote-control" in document
    assert "remote-control start" in document
    assert "is **never** issued" in document
    # 3. What a toggle does to running sessions. This was the launch-order rule ("only
    # sessions started after the daemon is up"), until codex-cli 0.162.1 was measured starting
    # the daemon itself on every launch and restarting it on every toggle (BL-037).
    assert "starts the daemon itself" in document
    assert "running daemon whenever they change the preference" in document
    # 4. The pairing code is shown once and cannot be revoked from here.
    assert "pairing code is shown once" in document.lower()
    assert "nothing here can revoke one" in document


def test_the_compatibility_document_does_not_report_an_absent_daemon_as_off() -> None:
    """The distinction the whole feature turns on, stated where an operator will read it."""
    document = Path("docs/profile-compatibility.md").read_text(encoding="utf-8")

    assert "the preference outlives the daemon" in document
    assert "not reported as off" in document


def test_the_compatibility_document_names_the_install_this_feature_needs() -> None:
    """The precondition that `--version` and `--help` both hide.

    Found by running the live drill: the whole daemon surface requires OpenAI's standalone
    install, and every cheap probe an operator (or a plan's Preflight) would reach for passes
    without it. A document that describes the feature and omits this sends someone to press a
    button that cannot work.
    """
    document = Path("docs/profile-compatibility.md").read_text(encoding="utf-8")

    assert "standalone Codex install" in document
    assert "not the npm package" in document
    # The distinction, because the first version of this document got it wrong and this test
    # pinned the error: only the verbs that *start* a daemon need the standalone install. The
    # preference verbs work on either distribution, which is why the reading on such a host is
    # `no daemon` rather than `unreachable`.
    assert "verbs that *start* one" in document
    assert "work on either\ndistribution" in document
    assert "the reading is `no daemon`" in document


def _row(profile: ProfileDefinition) -> dict[str, str]:
    """One agent's row of the profile table, by column."""
    lines = Path("docs/profile-compatibility.md").read_text(encoding="utf-8").splitlines()
    head = next(line for line in lines if line.startswith("| Profile |"))
    (row,) = [line for line in lines if line.startswith(f"| `{profile.profile_id}` |")]
    return dict(
        zip(
            [cell.strip() for cell in head.strip("|").split("|")],
            [cell.strip() for cell in row.strip("|").split("|")],
            strict=True,
        )
    )


def _launches(profile: ProfileDefinition) -> set[str]:
    """Every command line a launch of this agent can be, as the document spells one."""
    spelled = {"{managed_name}": "ra-<uuid>", "{server}": "http://127.0.0.1:<port>"}
    forms = [profile.launch_argv]
    if profile.remote_control_argv is not None:
        forms.append(profile.remote_control_argv)
    recipe = _PRIVATE_SESSIONS.get(str(profile.profile_id))
    if recipe is not None:
        for form in (recipe.arguments, recipe.served_arguments, recipe.shared_arguments):
            assert form is not None
            forms.append((profile.executable, *form, "<id>"))
    return {" ".join(spelled.get(word, word) for word in form) for form in forms}


def _quoted(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


@pytest.mark.parametrize("profile", closed_profiles(), ids=lambda p: str(p.profile_id))
def test_each_row_says_what_the_registry_declares(profile: ProfileDefinition) -> None:
    """Four cells an operator reads against a live pane, each compared with what the code uses.

    Whole cells, not a phrase found somewhere in them: Codex's row listed flags no launch adds
    and a readiness sign nothing looks for, beside text that was right.
    """
    row = _row(profile)
    descriptor = next(d for d in provider_descriptors() if d.profile_id == profile.profile_id)

    assert set(_quoted(row["Fixed launch argv"])) == _launches(profile)

    assert _quoted(row["Readiness evidence"]) == [_READINESS_MARKERS[str(profile.profile_id)]]

    keys = [_KEY_NAMES.get(key, f"`{key}`") for key in profile.graceful_keys]
    assert row["Fixed graceful exit"] == ", ".join(keys)

    trust, dialog = row["Availability/auth/trust"], descriptor.trust_dialog
    if dialog is None:
        assert _quoted(trust) == [] and "raises no folder-trust dialog" in trust
    else:
        yes = dialog.affirmative if dialog.answer_keys is None else dialog.answer_keys[0]
        assert _quoted(trust) == [dialog.question, yes]


def test_the_readme_counts_the_profiles_there_are() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    counted = re.findall(r"only (\w+) fixed interactive profiles", readme)
    assert counted == [_COUNT_WORDS[len(closed_profiles())]]
