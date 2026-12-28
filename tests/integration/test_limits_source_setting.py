"""The config-backed limits-source setting: the one writer a Settings row reaches.

Integration rather than unit, because the thing under test is the seam between a port-shaped
capability and `config`'s real reader and writer -- and `write_limits_key`'s refusals are the
half that matters. It refuses several shapes an owner can produce by hand, and the port's
contract is that none of them reaches a screen as an exception; the row finds out by reading
back and seeing its own intention missing.

It lives in `composition/` rather than in an adapter for a reason `check_imports.py` enforces:
`adapters/agents/claude` is not a driver adapter and may not import `remote_agents.config` at
all. Sub-plan 01 hit the same wall on the read side and answered it the same way -- the root
hands the adapter a switch built by `limits_switch_from_config` rather than letting the package
open the file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.composition.limits_source import (
    ConfigChoiceSetting,
    ConfigRestartResumeSetting,
    ConfigResumeSetting,
)
from remote_agents.config import (
    AGY_LIMITS_SOURCES,
    CLAUDE_LIMITS_SOURCES,
    CURSOR_LIMITS_SOURCES,
    DEFAULT_AGY_LIMITS_SOURCE,
    DEFAULT_CLAUDE_LIMITS_SOURCE,
    DEFAULT_CURSOR_LIMITS_SOURCE,
    DEFAULT_OPENCODE_LIMITS_SOURCE,
    OPENCODE_LIMITS_SOURCES,
    ConfigError,
    read_limits_choice,
)

_CONFIG = """
[paths]
dev_root = "/tmp/dev"

[limits]
claude_context_window = 200000
"""


def _claude(path: Path) -> ConfigChoiceSetting:
    return ConfigChoiceSetting(
        path, "claude_limits_source", CLAUDE_LIMITS_SOURCES, DEFAULT_CLAUDE_LIMITS_SOURCE
    )


def _cursor(path: Path) -> ConfigChoiceSetting:
    return ConfigChoiceSetting(
        path, "cursor_limits_source", CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE
    )


def _opencode(path: Path) -> ConfigChoiceSetting:
    return ConfigChoiceSetting(
        path, "opencode_limits_source", OPENCODE_LIMITS_SOURCES, DEFAULT_OPENCODE_LIMITS_SOURCE
    )


def _agy(path: Path) -> ConfigChoiceSetting:
    return ConfigChoiceSetting(
        path, "agy_limits_source", AGY_LIMITS_SOURCES, DEFAULT_AGY_LIMITS_SOURCE
    )


_SWITCHES = [
    pytest.param(_claude, "claude_limits_source", "status-line", "usage-api", id="claude"),
    pytest.param(_cursor, "cursor_limits_source", "off", "usage-api", id="cursor"),
    pytest.param(_opencode, "opencode_limits_source", "off", "usage-api", id="opencode"),
    pytest.param(_agy, "agy_limits_source", "off", "usage-command", id="agy"),
]


def _config(tmp_path: Path, body: str = _CONFIG) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


async def test_a_default_config_reads_as_the_hop(tmp_path: Path) -> None:
    setting = _claude(_config(tmp_path))

    assert await setting.read() == DEFAULT_CLAUDE_LIMITS_SOURCE


async def test_a_written_source_reads_back_through_the_config(tmp_path: Path) -> None:
    """Through `config`'s own reader, not the object's memory -- a setting that cached its
    last write would report success for a write the file refused."""
    path = _config(tmp_path)
    setting = _claude(path)

    await setting.write("usage-api")

    assert await setting.read() == "usage-api"
    assert (
        read_limits_choice(
            path, "claude_limits_source", CLAUDE_LIMITS_SOURCES, DEFAULT_CLAUDE_LIMITS_SOURCE
        )
        == "usage-api"
    )


async def _read_back(setting) -> str:
    """What a Settings row gets: the value, or that the file cannot be read."""
    try:
        return str(await setting.read())
    except ConfigError:
        return "cannot be read"


@pytest.mark.parametrize("make", [ConfigResumeSetting, ConfigRestartResumeSetting])
async def test_a_resume_row_states_no_default_for_a_file_that_cannot_be_read(
    tmp_path: Path, make
) -> None:
    path = _config(tmp_path, _CONFIG + "\nmistake = 1,\n")
    assert await _read_back(make(path)) == "cannot be read"
    assert await _read_back(make(tmp_path / "absent.toml")) == "True"


async def test_writing_keeps_every_other_byte_of_the_owner_s_file(tmp_path: Path) -> None:
    """DEC-088's whole argument: this is a hand-written document with one line changed, never
    a re-render of the schema."""
    body = _CONFIG + '\n# a comment the owner wrote\nclaude_limits_source = "status-line"\n'
    path = _config(tmp_path, body)
    setting = _claude(path)

    await setting.write("usage-api")

    written = path.read_text(encoding="utf-8")
    assert "# a comment the owner wrote" in written
    assert "claude_context_window = 200000" in written
    assert 'dev_root = "/tmp/dev"' in written


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("this is not toml at all [[[", "a file that does not parse"),
        ('[paths]\ndev_root = "/tmp/dev"\n', "a file with no [limits] table"),
    ],
)
async def test_a_refused_write_is_not_an_exception_and_the_read_back_reports_it(
    tmp_path: Path, body: str, why: str
) -> None:
    """The port's contract, and the one the Settings row depends on: `write` never raises, so
    the row detects a refusal by the read-back not being what it asked for."""
    path = _config(tmp_path, body)
    setting = _claude(path)

    await setting.write("usage-api")

    assert await _read_back(setting) in ("cannot be read", "status-line"), why


async def test_a_missing_config_file_reads_as_the_default_and_refuses_the_write(
    tmp_path: Path,
) -> None:
    """A host that never ran `serve` has no file. Reading is the default; writing declines
    rather than minting a config this project did not render."""
    setting = _claude(tmp_path / "absent.toml")

    assert await setting.read() == DEFAULT_CLAUDE_LIMITS_SOURCE
    await setting.write("usage-api")
    assert await setting.read() == DEFAULT_CLAUDE_LIMITS_SOURCE


async def test_a_value_outside_the_closed_set_is_refused_rather_than_stored(
    tmp_path: Path,
) -> None:
    """The reader forgives an unknown source; the writer must not be what creates one."""
    path = _config(tmp_path)
    setting = _claude(path)

    await setting.write("carrier-pigeon")

    assert await setting.read() == DEFAULT_CLAUDE_LIMITS_SOURCE


async def test_the_resume_switch_defaults_on_and_round_trips_through_the_config(
    tmp_path: Path,
) -> None:
    from remote_agents.composition.limits_source import ConfigResumeSetting
    from remote_agents.config import read_resume_after_limit

    path = _config(tmp_path)
    setting = ConfigResumeSetting(path)

    assert await setting.read() is True
    await setting.write(False)
    assert await setting.read() is False
    assert read_resume_after_limit(path) is False
    await setting.write(True)
    assert await setting.read() is True


async def test_a_refused_resume_write_is_not_an_exception(tmp_path: Path) -> None:
    from remote_agents.composition.limits_source import ConfigResumeSetting

    path = _config(tmp_path, '[paths]\ndev_root = "/tmp/dev"\n')
    setting = ConfigResumeSetting(path)

    await setting.write(False)

    assert await setting.read() is True
    assert path.read_text(encoding="utf-8") == '[paths]\ndev_root = "/tmp/dev"\n'


async def test_the_service_reads_a_half_edited_resume_switch_as_off(tmp_path: Path) -> None:
    """The bot composition's switch read, not the Settings row's: a doubt is off."""
    from remote_agents.composition.service import _resume_switch

    path = _config(tmp_path, '[limits]\nresume_after_limit = "false"\n')
    assert await _resume_switch(object(), path)() is False
    path.write_text("[limits]\nmax_label_length = 40\n", encoding="utf-8")
    assert await _resume_switch(object(), path)() is True
    assert await _resume_switch(None, path)() is False


async def test_the_rollover_switch_defaults_off_and_round_trips_through_the_config(
    tmp_path: Path,
) -> None:
    """Read afresh on every call: a later pass asks this each run, so a flip needs no restart."""
    from remote_agents.composition.limits_source import ConfigRolloverSetting
    from remote_agents.config import read_auto_rollover

    path = _config(tmp_path)
    setting = ConfigRolloverSetting(path)

    assert await setting.read() is False
    await setting.write(True)
    assert await setting.read() is True
    assert read_auto_rollover(path) is True
    path.write_text(_CONFIG, encoding="utf-8")
    assert await setting.read() is False, "a hand-edit underneath is read on the next call"


@pytest.mark.parametrize(
    ("setting_for", "asked"),
    [("ConfigRolloverSetting", True), ("ConfigEarlyResetSetting", "off")],
)
async def test_a_broken_file_is_not_told_by_the_default(tmp_path: Path, setting_for, asked) -> None:
    """A row would draw the default as if the file said so (BL-192)."""
    from remote_agents.composition import limits_source

    path = _config(tmp_path, "this is not toml [[[\n")
    setting = getattr(limits_source, setting_for)(path)

    with pytest.raises(ConfigError, match="cannot read config.toml"):
        await setting.write(asked)
    with pytest.raises(ConfigError, match="cannot read config.toml"):
        await setting.read()

    assert path.read_text(encoding="utf-8") == "this is not toml [[[\n"


async def test_the_cursor_switch_defaults_off_and_round_trips_through_the_config(
    tmp_path: Path,
) -> None:
    path = _config(tmp_path)
    setting = _cursor(path)

    assert await setting.read() == "off"
    await setting.write("usage-api")
    assert await setting.read() == "usage-api"
    assert (
        read_limits_choice(
            path, "cursor_limits_source", CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE
        )
        == "usage-api"
    )
    await setting.write("off")
    assert await setting.read() == "off"


async def test_the_claude_and_cursor_switches_flip_without_disturbing_each_other(
    tmp_path: Path,
) -> None:
    """Two keys, one writer: each flip changes its own line and leaves the other's value."""

    path = _config(tmp_path, _CONFIG + "\n# a comment the owner wrote\n")
    claude = _claude(path)
    cursor = _cursor(path)

    await cursor.write("usage-api")
    assert (await claude.read(), await cursor.read()) == ("status-line", "usage-api")

    await claude.write("usage-api")
    assert (await claude.read(), await cursor.read()) == ("usage-api", "usage-api")

    await cursor.write("off")
    assert (await claude.read(), await cursor.read()) == ("usage-api", "off")

    await claude.write("status-line")
    assert (await claude.read(), await cursor.read()) == ("status-line", "off")

    written = path.read_text(encoding="utf-8")
    assert "# a comment the owner wrote" in written
    assert written.count("claude_limits_source =") == 1
    assert written.count("cursor_limits_source =") == 1


async def test_the_opencode_switch_defaults_off_and_round_trips_through_the_config(
    tmp_path: Path,
) -> None:
    path = _config(tmp_path)
    setting = _opencode(path)

    assert await setting.read() == "off"
    await setting.write("usage-api")
    assert await setting.read() == "usage-api"
    assert (
        read_limits_choice(
            path, "opencode_limits_source", OPENCODE_LIMITS_SOURCES, DEFAULT_OPENCODE_LIMITS_SOURCE
        )
        == "usage-api"
    )
    await setting.write("off")
    assert await setting.read() == "off"


async def test_opencode_and_cursor_switches_do_not_disturb_each_other(tmp_path: Path) -> None:

    path = _config(tmp_path, _CONFIG)
    cursor = _cursor(path)
    opencode = _opencode(path)

    await opencode.write("usage-api")
    assert (await cursor.read(), await opencode.read()) == ("off", "usage-api")
    await cursor.write("usage-api")
    assert (await cursor.read(), await opencode.read()) == ("usage-api", "usage-api")
    await opencode.write("off")
    assert (await cursor.read(), await opencode.read()) == ("usage-api", "off")


async def test_a_refused_opencode_write_is_not_an_exception_and_reads_back_off(
    tmp_path: Path,
) -> None:

    for body in ("this is not toml at all [[[", '[paths]\ndev_root = "/tmp/dev"\n'):
        path = _config(tmp_path, body)
        setting = _opencode(path)

        await setting.write("usage-api")
        await setting.write("carrier-pigeon")

        assert await _read_back(setting) in ("cannot be read", "off")
        assert path.read_text(encoding="utf-8") == body


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("this is not toml at all [[[", "a file that does not parse"),
        ('[paths]\ndev_root = "/tmp/dev"\n', "a file with no [limits] table"),
    ],
)
async def test_a_refused_cursor_write_is_not_an_exception_and_reads_back_off(
    tmp_path: Path, body: str, why: str
) -> None:

    path = _config(tmp_path, body)
    setting = _cursor(path)

    await setting.write("usage-api")
    await setting.write("carrier-pigeon")

    assert await _read_back(setting) in ("cannot be read", "off"), why
    assert path.read_text(encoding="utf-8") == body


async def test_the_restart_resume_switch_defaults_on_and_round_trips_through_the_config(
    tmp_path: Path,
) -> None:
    """Read afresh on every call, and written under `[restart]` by the one writer (DEC-088)."""
    from remote_agents.composition.limits_source import ConfigRestartResumeSetting
    from remote_agents.config import read_resume_interrupted

    path = _config(tmp_path)
    setting = ConfigRestartResumeSetting(path)

    assert await setting.read() is True
    await setting.write(False)
    assert await setting.read() is False
    assert read_resume_interrupted(path, when_unsure=True) is False
    assert "[restart]\nresume_interrupted = false" in path.read_text(encoding="utf-8")
    path.write_text(_CONFIG, encoding="utf-8")
    assert await setting.read() is True, "a hand-edit underneath is read on the next call"


async def test_a_refused_restart_resume_write_is_not_an_exception(tmp_path: Path) -> None:
    from remote_agents.composition.limits_source import ConfigRestartResumeSetting

    path = _config(tmp_path, "this is not toml [[[\n")
    setting = ConfigRestartResumeSetting(path)

    await setting.write(False)

    assert path.read_text(encoding="utf-8") == "this is not toml [[[\n"


@pytest.mark.parametrize(("build", "key", "default", "other"), _SWITCHES)
@pytest.mark.parametrize(
    "shape", ["absent", "unreadable", "malformed", "unknown value", "not a table"]
)
async def test_a_switch_no_file_states_is_its_default_and_one_nobody_can_read_is_not(
    tmp_path: Path, build, key: str, default: str, other: str, shape: str
) -> None:
    """The default where the file is absent, names a value outside the closed set, or has no
    `limits` table. A file that cannot be read may say the other value, so a row must not say
    "off" for it (red if it does)."""
    path = tmp_path / "config.toml"
    if shape == "unreadable":
        path.write_bytes(b"\xff\xfe not utf-8")
    elif shape == "malformed":
        path.write_text("[limits\n", encoding="utf-8")
    elif shape == "unknown value":
        path.write_text(f'[limits]\n{key} = "from-a-later-version"\n', encoding="utf-8")
    elif shape == "not a table":
        path.write_text('limits = "flat"\n', encoding="utf-8")
    unread = shape in ("unreadable", "malformed")
    assert await _read_back(build(path)) == ("cannot be read" if unread else default)


@pytest.mark.parametrize(("build", "key", "default", "other"), _SWITCHES)
async def test_every_switch_writes_through_the_one_config_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build, key: str, default: str, other: str
) -> None:
    """The write goes through `config.write_config_key` under the switch's own table and key, and
    the value reads back. Red if a second writer appears."""
    from remote_agents import config
    from remote_agents.composition import limits_source

    calls: list[tuple] = []
    real = config.write_config_key

    def spy(path, table, written_key, value):
        calls.append((table, written_key, value))
        return real(path, table, written_key, value)

    monkeypatch.setattr(limits_source, "write_config_key", spy)
    path = _config(tmp_path)
    setting = build(path)

    await setting.write(other)

    assert calls == [("limits", key, other)]
    assert await setting.read() == other


@pytest.mark.parametrize(("build", "key", "default", "other"), _SWITCHES)
async def test_every_refused_write_leaves_the_read_back_unchanged(
    tmp_path: Path, build, key: str, default: str, other: str
) -> None:
    """A file the writer refuses (no `[limits]` table) is not an exception, and the switch
    still reads what it read before the press."""
    path = _config(tmp_path, '[paths]\ndev_root = "/tmp/dev"\n')
    setting = build(path)
    before = path.read_bytes()

    await setting.write(other)

    assert await setting.read() == default
    assert path.read_bytes() == before


async def test_a_provider_accounts_switch_is_a_key_of_its_own_table(tmp_path: Path) -> None:
    """The two tables never answer for each other (DEC-200)."""
    path = _config(tmp_path)
    account = ConfigChoiceSetting(
        path, "some-account", ("off", "on"), "off", table="limit_accounts"
    )
    twin = ConfigChoiceSetting(path, "some-account", ("off", "on"), "off")

    await account.write("on")

    assert (await account.read(), await twin.read()) == ("on", "off")


async def test_the_rollover_pass_and_its_rows_take_a_broken_file_for_off(tmp_path: Path) -> None:
    """The Settings row says that it could not be read; what acts on the switch stays idle."""
    from remote_agents.application.rollover_book import _switch_on
    from remote_agents.composition.limits_source import ConfigRolloverSetting
    from remote_agents.composition.service import _rollover_switch

    path = _config(tmp_path, _CONFIG + "\n[rollover]\nauto_rollover = true\n")
    setting = ConfigRolloverSetting(path)
    assert await _rollover_switch(path)() is await _switch_on(setting) is True

    path.write_text(path.read_text(encoding="utf-8") + "broken = = 1\n", encoding="utf-8")
    assert await _rollover_switch(path)() is await _switch_on(setting) is False
