"""Codex's screen-check recipe: what its throwaway home holds.

Measured 2026-12-20 on the macOS drill host's Codex 0.165 (0.179 current): the first start
fetched the latest version into the throwaway home, and the second start (`shell-start`) opened
on "Update available · 0.165.0 → 0.179.0" instead of the composer. The check then read FAIL, a
false "screen changed" on any host with an outdated Codex. With the startup update check off it
passed three times in a row.
"""

from __future__ import annotations

import tomllib

from remote_agents.adapters.agents.registry import provider_descriptors


def _config() -> dict:
    (codex,) = [d for d in provider_descriptors() if str(d.profile_id) == "codex"]
    recipe = codex.screen_check
    assert recipe is not None
    return tomllib.loads(recipe.files[".codex/config.toml"].replace("{project}", "/p"))


def test_the_check_s_codex_never_offers_an_update() -> None:
    assert _config()["check_for_update_on_startup"] is False


def test_the_check_s_project_is_still_trusted() -> None:
    assert _config()["projects"]["/p"]["trust_level"] == "trusted"
