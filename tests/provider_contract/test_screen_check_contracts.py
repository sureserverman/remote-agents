"""What a descriptor declares about starting its agent with no login, for the screen check.

A `screen_check` is a capability like any other (DEC-061): `None` says the agent cannot reach
its composer without the owner's login, so its screens are never checked. A
declared recipe is run by `adapters/tmux/screen_check.py` in a throwaway home; these
contracts hold the recipe to that home, so nothing it writes or names can reach the owner's
own login or configuration.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import pytest
from kit import drive_or_skip

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.ports.screen_check import ScreenCheck

#: Names of files that hold a real login. A recipe may write a dummy `auth.json` only inside
#: the throwaway home, as a relative path; it may never name the owner's copy.
_CREDENTIAL_NAMES = (".credentials.json", "auth.json")


#: An absolute path: a `/` at the start of a value or after a quote, `=` or space.
_ABSOLUTE = re.compile(r"""(?:^|(?<=[\s"'=]))/[^\s"']*""")


def _fill(text: str, home: Path, project: Path) -> str:
    return text.replace("{home}", str(home)).replace("{project}", str(project))


def _values(recipe: ScreenCheck) -> list[str]:
    return [
        *recipe.files.values(),
        *recipe.environment.values(),
        *recipe.arguments,
    ]


def test_every_descriptor_declares_a_screen_check_or_none(descriptor) -> None:
    recipe = drive_or_skip(descriptor, "screen_check")
    assert isinstance(recipe, ScreenCheck)


def test_every_declared_file_lands_inside_the_throwaway_home(descriptor, tmp_path) -> None:
    recipe = drive_or_skip(descriptor, "screen_check")
    home, project = tmp_path / "home", tmp_path / "project"
    for relative in recipe.files:
        path = PurePosixPath(relative)
        assert not path.is_absolute(), relative
        assert ".." not in path.parts, relative
        assert "{" not in relative, f"a file path is a plain relative path: {relative}"
        assert (home / relative).resolve().is_relative_to(home.resolve()), relative
    for value in _values(recipe):
        filled = _fill(value, home, project)
        # Every absolute path a recipe writes or passes is one it was given: none of its own.
        for path in _ABSOLUTE.findall(filled):
            assert path.startswith((str(home), str(project))), f"{path} in {value!r}"


def test_no_declared_value_names_the_owners_home_or_a_real_login(descriptor) -> None:
    recipe = drive_or_skip(descriptor, "screen_check")
    owner_home = str(Path.home())
    for value in [*_values(recipe), *recipe.environment, *recipe.files]:
        assert owner_home not in value, value
        assert "~" not in value, value
        assert "$HOME" not in value and "${HOME}" not in value, value
    for value in [*_values(recipe), *recipe.environment.values()]:
        for name in _CREDENTIAL_NAMES:
            assert name not in value, f"{descriptor.profile_id} names {name} in {value!r}"
    for relative in recipe.files:
        if PurePosixPath(relative).name in _CREDENTIAL_NAMES:
            assert PurePosixPath(relative).name != ".credentials.json", relative


def test_the_environment_points_only_into_the_throwaway_home(descriptor) -> None:
    recipe = drive_or_skip(descriptor, "screen_check")
    for name, value in recipe.environment.items():
        if "/" in value:
            assert value.startswith(("{home}", "{project}")), f"{name}={value}"


def test_the_declared_checks_are_the_measured_agents() -> None:
    declared = {
        str(descriptor.profile_id): descriptor.screen_check for descriptor in provider_descriptors()
    }
    assert {name for name, recipe in declared.items() if recipe is not None} == {
        "codex",
        "claude",
        "opencode",
        "cursor-agent",
        "pi",
    }
    assert declared["codex"].shell_mode and declared["claude"].shell_mode
    for profile in ("opencode", "cursor-agent", "pi"):
        assert not declared[profile].shell_mode, profile
    # A new home stops at terms that only the owner can accept, so it needs a login.
    assert declared["agy"] is None


@pytest.mark.parametrize("profile", ["codex", "claude"])
def test_a_shell_check_is_declared_only_where_a_shell_pattern_is(profile) -> None:
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == profile]
    assert descriptor.screen_check.shell_mode
    assert descriptor.composer is not None and descriptor.composer.shell is not None


# --- opening keys and the dialog that stands in for idle (BL-155) ---------------------------


def _every_screen_check() -> list[tuple[str, object]]:
    return [(str(d.profile_id), d) for d in provider_descriptors() if d.screen_check is not None]


#: The tmux keys an opening may press: none submits a line (`Enter`, `C-m`, `C-j` and their
#: other spellings are left out). The check types a draft and never sends it.
_OPENING_KEYS = {"Escape", "Tab", "BTab", "Up", "Down", "Left", "Right", "Space"}


@pytest.mark.parametrize(("key", "screens"), _every_screen_check())
def test_no_opening_key_submits(key, screens) -> None:
    assert set(screens.screen_check.opening_keys) <= _OPENING_KEYS, key


@pytest.mark.parametrize(("key", "screens"), _every_screen_check())
def test_a_dialog_standing_in_for_idle_is_one_the_screens_leave_to_the_owner(key, screens):
    recipe = screens.screen_check
    if recipe.idle_dialog is None:
        return
    assert recipe.opening_keys, f"{key}: an idle dialog with no opening keys"
    assert recipe.idle_dialog in screens.composer.owner_dialogs, key


def test_the_agents_with_no_sign_in_screen_open_on_their_composer() -> None:
    declared = {str(d.profile_id): d.screen_check for d in provider_descriptors()}
    for profile in ("codex", "claude", "opencode", "pi"):
        assert declared[profile].opening_keys == (), profile
        assert declared[profile].idle_dialog is None, profile


def test_grok_presses_esc_past_its_sign_in_screen_to_the_signed_out_composer() -> None:
    (grok,) = [screens for key, screens in _every_screen_check() if key == "cursor-agent"]
    recipe = grok.screen_check
    assert recipe.opening_keys == ("Escape",)
    assert recipe.idle_dialog is not None and recipe.idle_dialog.names == "a signed-out Grok Build"
    assert not recipe.shell_mode


def test_grok_s_recipe_reads_its_recorded_throwaway_home_screens() -> None:
    """Task 2.1's captures, read the way the check's steps read them."""
    from remote_agents.adapters.tmux.composer import owner_dialog
    from remote_agents.adapters.tmux.screen_check import reads_idle

    (grok,) = [screens for key, screens in _every_screen_check() if key == "cursor-agent"]
    recipe = grok.screen_check
    folder = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration" / "throwaway_home"
    sign_in = (folder / "sign_in.txt").read_text(encoding="utf-8")
    idle = (folder / "signed_out_idle.txt").read_text(encoding="utf-8")
    assert owner_dialog(sign_in, grok) not in (None, recipe.idle_dialog)
    assert not reads_idle(sign_in, "", grok, recipe)
    assert reads_idle(idle, "", grok, recipe)


#: What Grok draws that is not idle, each added to the signed-out idle capture below its notice.
_NOT_IDLE_WITH_THE_NOTICE = {
    "exit notice": "  Ctrl+d:press again to quit",
    "busy spinner": "  ⠋ Thinking  [stop]",
    "busy hint": "  Ctrl+c:cancel",
    "plan card": "  a approve | s request changes",
    "trust question": "  Grok Build may run commands in this folder",
    "permission card": " 1/3:select",
}


@pytest.mark.parametrize("extra", sorted(_NOT_IDLE_WITH_THE_NOTICE.values()))
def test_the_signed_out_notice_stands_in_for_idle_only_when_nothing_else_is_drawn(extra) -> None:
    """The notice may stand in for idle; any other dialog or a running turn still refuses."""
    from remote_agents.adapters.tmux.screen_check import reads_idle

    (grok,) = [screens for key, screens in _every_screen_check() if key == "cursor-agent"]
    folder = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration" / "throwaway_home"
    lines = (folder / "signed_out_idle.txt").read_text(encoding="utf-8").split("\n")
    at = next(i for i, line in enumerate(lines) if "Signed out:" in line) + 1
    capture = "\n".join([*lines[:at], extra, *lines[at:]])
    assert not reads_idle(capture, "", grok, grok.screen_check)


def test_pi_s_recipe_stays_offline_and_reads_its_signed_out_screen() -> None:
    from remote_agents.adapters.tmux.screen_check import reads_idle

    (pi,) = [screens for key, screens in _every_screen_check() if key == "pi"]
    recipe = pi.screen_check
    # With no login and no such word Pi would ask the network for its newest version.
    assert recipe.environment == {"PI_OFFLINE": "1"}
    # The check runs under the owner's home, whose `.agents/skills` Pi would ask to trust.
    assert recipe.arguments == ("--no-approve",)
    folder = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "pi"
    signed_out = (folder / "idle_signed_out.txt").read_text(encoding="utf-8")
    assert reads_idle(signed_out, "", pi, recipe)
    for other in ("draft.txt", "busy.txt", "menu.txt"):
        assert not reads_idle((folder / other).read_text(encoding="utf-8"), "", pi, recipe), other
