"""The one list of Settings sections both surfaces draw (ARCH-07)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace

import pytest
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.application.early_reset_setting import EARLY_RESET_LABELS, EARLY_RESET_ROW
from remote_agents.application.host_remote_control import (
    OPENCODE_PAIRING_ROW,
    opencode_pairing_word,
)
from remote_agents.application.model_defaults import ModelDefaultSettings
from remote_agents.application.permission_presets import PermissionSettings, permission_word
from remote_agents.application.remote_control_default import REMOTE_CONTROL_DEFAULT_LABELS
from remote_agents.application.restart_resume_setting import (
    RESTART_RESUME_LABELS,
    RESTART_RESUME_ROW,
)
from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_ROW
from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_ROW
from remote_agents.application.settings_sections import SettingKind, settings_sections
from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import ModelDefaults, PermissionPreset
from remote_agents.ports.host_pairing import PairingReading, PairingState, RemoteRouteState

OWNER, CHAT = 7, 11

#: One wired capability for each section the bot draws, by the field of `Backend` it is.
_ONE_EACH = {
    "Remote Control": {"host_pairing": object()},
    "Launch permissions": {"permission_presets": object()},
    "Model and effort": {"model_defaults": object()},
    "Usage limits": {"early_reset_notice": object()},
    "Recovery": {"auto_rollover": object()},
}
_WIRED = {field: port for fields in _ONE_EACH.values() for field, port in fields.items()}


def _backend(**fields: object):
    return replace(backend_for(sessions=SessionUseCaseDouble()), **fields)


def _section(title: str, **fields: object):
    return next(s for s in settings_sections(_backend(**fields)) if s.title == title)


def test_the_six_sections_are_in_one_order() -> None:
    assert [section.title for section in settings_sections(_backend())] == [
        "Remote Control",
        "Launch permissions",
        "Model and effort",
        "Usage limits",
        "Recovery",
        "This terminal",
    ]


def test_the_model_section_holds_a_model_row_and_an_effort_row() -> None:
    rows = _section("Model and effort").rows
    assert rows == (SettingKind.MODEL, SettingKind.EFFORT)
    assert SettingKind.MODEL not in _section("Launch permissions").rows
    assert SettingKind.EFFORT not in _section("Launch permissions").rows


def test_each_declaring_agent_has_a_model_and_effort_row_and_no_other_does() -> None:
    declarations = {
        ProfileId("claude"): ModelDefaults(
            ProfileId("claude"), ModelDefaultWay.LAUNCH, ("low", "high")
        ),
        ProfileId("codex"): ModelDefaults(ProfileId("codex"), ModelDefaultWay.AFTER_LAUNCH),
    }

    class _Store:
        async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
            return None, None

        async def write_model(self, profile_id: ProfileId, value: str) -> None:
            raise AssertionError("not written")

        async def write_effort(self, profile_id: ProfileId, value: str) -> None:
            raise AssertionError("not written")

    settings = ModelDefaultSettings(
        _Store(),
        declarations=declarations,
        names={ProfileId("claude"): "Claude", ProfileId("codex"): "Codex", ProfileId("pi"): "Pi"},
    )
    rows = [
        row
        for profile_id in settings.profiles
        for row in (settings.model_row(profile_id), settings.effort_row(profile_id))
    ]
    assert rows == ["Claude model", "Claude effort", "Codex model", "Codex effort"]
    assert ProfileId("pi") in settings.unoffered
    assert "Pi" not in " ".join(rows)


def test_every_kind_of_row_is_in_exactly_one_section() -> None:
    held = Counter(kind for section in settings_sections(_backend()) for kind in section.rows)
    assert held == Counter(SettingKind)


def test_the_early_reset_notice_is_a_usage_limits_row() -> None:
    assert SettingKind.EARLY_RESET in _section("Usage limits").rows
    assert SettingKind.EARLY_RESET not in _section("Recovery").rows


def test_no_section_and_no_kind_names_an_agent() -> None:
    words = " ".join(
        [str(kind) for kind in SettingKind]
        + [f"{section.key} {section.title}" for section in settings_sections(_backend())]
    )
    for descriptor in provider_descriptors():
        for name in (str(descriptor.profile_id), descriptor.name):
            assert not re.search(rf"\b{re.escape(name)}\b", words, re.IGNORECASE), name


@pytest.mark.parametrize("title", list(_ONE_EACH))
def test_a_section_is_wired_by_any_one_of_its_settings(title: str) -> None:
    assert not _section(title).wired
    assert _section(title, **_ONE_EACH[title]).wired


def test_only_this_terminal_is_the_console_s_alone_and_it_is_always_there() -> None:
    alone = [section for section in settings_sections(_backend()) if section.console_only]
    assert [(section.title, section.wired) for section in alone] == [("This terminal", True)]


async def _root(**fields: object):
    bot = build_private_bot(OWNER, CHAT, backend=_backend(**fields))
    screen = await bot.settings.root()
    drawn = []
    for button in (button for row in screen.keyboard for button in row):
        state = bot.callbacks.reread(button.callback_data, owner_id=OWNER, chat_id=CHAT)
        drawn.append((unmarked(button.text).strip(), state.action, state.entity_id))
    return screen.text, drawn


async def test_the_bot_draws_the_five_shared_sections_with_the_strings_it_minted_before() -> None:
    """A Settings message already on the phone answers by these strings, so none may change."""
    _text, drawn = await _root(**_WIRED)
    assert drawn == [
        ("Remote Control", "settings.section", "remote"),
        ("Launch permissions", "settings.permissions.open", "default"),
        ("Model and effort", "settings.section", "model"),
        ("Usage limits", "settings.section", "limits"),
        ("Recovery", "settings.section", "recovery"),
    ]


async def test_the_bot_says_which_sections_have_nothing_wired() -> None:
    text, drawn = await _root()
    assert drawn == []
    for title in _ONE_EACH:
        assert f"<b>{title}</b>\nunavailable on this machine" in text
    assert "This terminal" not in text


# --- The words of a row: a title and a value that fit one line ---------------------------------

ROW_CELLS, VALUE_CELLS = 30, 24


def _declared_remote_rows() -> list[str]:
    descriptors = provider_descriptors()
    return [
        spec.row
        for descriptor in descriptors
        for spec in (descriptor.remote_control_default, descriptor.remote_control)
        if spec is not None
    ]


def test_each_declared_remote_control_row_says_what_it_is_about() -> None:
    assert sorted(_declared_remote_rows()) == [
        "Antigravity · new sessions",
        "Antigravity · this computer",
        "Claude · new sessions",
        "Codex · this computer",
        "Grok · this computer",
    ]


def test_every_row_title_fits_and_none_is_used_twice() -> None:
    declarations = {
        d.profile_id: d.model_defaults
        for d in provider_descriptors()
        if d.model_defaults is not None
    }
    names = {d.profile_id: d.name for d in provider_descriptors()}
    model_settings = ModelDefaultSettings(
        object(),  # type: ignore[arg-type]
        declarations=declarations,
        names=names,
    )
    titles = [
        *_declared_remote_rows(),
        OPENCODE_PAIRING_ROW,
        RESUME_ROW,
        RESTART_RESUME_ROW,
        ROLLOVER_ROW,
        EARLY_RESET_ROW,
        *(
            row
            for profile_id in model_settings.profiles
            for row in (
                model_settings.model_row(profile_id),
                model_settings.effort_row(profile_id),
            )
        ),
    ]
    assert set(declarations) == set(model_settings.profiles)
    assert OPENCODE_PAIRING_ROW == "OpenCode · this computer"
    assert len(set(titles)) == len(titles)
    for title in titles:
        assert 0 < cell_len(title) <= ROW_CELLS, title


@pytest.mark.parametrize(
    "words",
    [
        REMOTE_CONTROL_DEFAULT_LABELS,
        RESUME_LABELS,
        RESTART_RESUME_LABELS,
        ROLLOVER_LABELS,
        EARLY_RESET_LABELS,
        {preset: permission_word(preset) for preset in PermissionPreset},
    ],
    ids=["session default", "resume", "restart", "rollover", "early reset", "permissions"],
)
def test_every_value_has_a_word_of_its_own_that_fits(words) -> None:
    assert len(set(words.values())) == len(words)
    for word in words.values():
        assert 0 < cell_len(word) <= VALUE_CELLS, word


@pytest.mark.parametrize("state", PairingState, ids=str)
def test_every_pairing_reading_fits(state) -> None:
    said = {
        route: opencode_pairing_word(PairingReading(state, False, route=route))
        for route in RemoteRouteState
    }
    for route, word in said.items():
        assert 0 < cell_len(word) <= VALUE_CELLS, (route, word)
    if state in {PairingState.SERVING, PairingState.STOPPED}:
        assert len(set(said.values())) == len(said), "whether a route is open is on the row"


def test_an_agent_that_takes_no_preset_reads_none() -> None:
    settings = PermissionSettings(
        object(),  # type: ignore[arg-type]
        profiles={ProfileId("example"): (PermissionPreset.ASK,)},
        names={ProfileId("example"): "Example", ProfileId("other"): "Other"},
    )
    assert settings.row(ProfileId("example")) == "Example"
    assert settings.row(ProfileId("other")) == "Other"
    assert settings.word(ProfileId("example"), PermissionPreset.ASK) == "Ask me"
    assert settings.word(ProfileId("other"), None) == "none"
