"""What a descriptor declares about starting its agent with no login, for the screen check.

A `screen_check` is a capability like any other (DEC-061): `None` says the agent cannot reach
its composer without the owner's login, so its screens are never checked (Cursor, OD-1). A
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


def test_the_declared_checks_are_the_three_measured_agents() -> None:
    declared = {
        str(descriptor.profile_id): descriptor.screen_check for descriptor in provider_descriptors()
    }
    assert declared["cursor-agent"] is None, "Cursor needs a login (OD-1)"
    assert {name for name, recipe in declared.items() if recipe is not None} == {
        "codex",
        "claude",
        "opencode",
    }
    assert declared["codex"].shell_mode and declared["claude"].shell_mode
    assert not declared["opencode"].shell_mode


@pytest.mark.parametrize("profile", ["codex", "claude"])
def test_a_shell_check_is_declared_only_where_a_shell_pattern_is(profile) -> None:
    (descriptor,) = [d for d in provider_descriptors() if str(d.profile_id) == profile]
    assert descriptor.screen_check.shell_mode
    assert descriptor.composer is not None and descriptor.composer.shell is not None
