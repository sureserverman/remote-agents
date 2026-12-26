"""Whether a new Antigravity session starts connected, kept in this project's `config.toml`.

Antigravity has no setting of its own for this. The stage's rule: on only where the file states
`true`; whatever cannot be read is off, because no session starts connected then.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from remote_agents.adapters.agents.agy.remote_control_default import REMOTE_CONTROL_DEFAULT
from remote_agents.composition.limits_source import ConfigRemoteControlDefault
from remote_agents.config import ConfigError, describe_schema_drift, load_config
from remote_agents.domain.remote_control import RemoteControlDefault

ON, OFF = RemoteControlDefault.ON, RemoteControlDefault.OFF
NAME = "remote_control.agy_start_connected"

STORED = {
    "true": "\n[remote_control]\nagy_start_connected = true\n",
    "false": "\n[remote_control]\nagy_start_connected = false\n",
    "no table": "",
    "no key": "\n[remote_control]\n",
    "a word": '\n[remote_control]\nagy_start_connected = "yes"\n',
    "a number": "\n[remote_control]\nagy_start_connected = 1\n",
}


def _file(tmp_path: Path, stored: str) -> Path:
    path = tmp_path / "config.toml"
    if stored == "no file":
        return path
    if stored == "not TOML":
        path.write_text("[remote_control\nagy_start_connected = true\n")
        return path
    path.write_text(
        f'# the owner\'s own words\n[paths]\ndev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path}/r.yaml"\ndatabase_path = "{tmp_path}/s.sqlite3"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\nactivity_poll_seconds = 30\n"
        + STORED[stored]
    )
    return path


def _port(path: Path) -> ConfigRemoteControlDefault:
    assert REMOTE_CONTROL_DEFAULT.config_key is not None
    return ConfigRemoteControlDefault(path, REMOTE_CONTROL_DEFAULT.config_key)


@pytest.mark.parametrize(
    ("stored", "loaded"), [("true", True), ("false", False), ("no table", False), ("no key", False)]
)
def test_a_stated_word_loads_and_an_absent_one_is_off(tmp_path, stored, loaded) -> None:
    path = _file(tmp_path, stored)
    assert load_config(path).agy_start_connected is loaded
    assert describe_schema_drift(path)["readable"]


@pytest.mark.parametrize("stored", ["a word", "a number", "no file", "not TOML"])
def test_what_is_neither_is_refused_at_load(tmp_path, stored) -> None:
    path = _file(tmp_path, stored)
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    if stored.startswith("a "):
        assert NAME in str(refused.value) and "yes" not in str(refused.value)
        # What `doctor` prints of the file.
        assert any(NAME in line for line in describe_schema_drift(path)["invalid"])


@pytest.mark.parametrize("stored", [*STORED, "no file"])
async def test_only_a_stated_true_reads_on(tmp_path, stored) -> None:
    assert await _port(_file(tmp_path, stored)).read() is (ON if stored == "true" else OFF)


async def _reads_as_nothing(path: Path) -> None:
    """No row may say "off" of a file that nobody could read (BL-192)."""
    with pytest.raises(ConfigError, match="cannot read config.toml"):
        await _port(path).read()


@pytest.mark.parametrize("wanted", [ON, OFF])
@pytest.mark.parametrize("stored", STORED)
async def test_a_write_reads_back_and_keeps_every_other_line(tmp_path, stored, wanted) -> None:
    path = _file(tmp_path, stored)
    before = path.read_text().removesuffix(STORED[stored])
    await _port(path).write(wanted)
    assert await _port(path).read() is wanted
    assert load_config(path).agy_start_connected is (wanted is ON)
    word = "true" if wanted is ON else "false"
    assert path.read_text() == f"{before}\n[remote_control]\nagy_start_connected = {word}\n"


@pytest.mark.parametrize("stored", ["no file", "not TOML", "read only"])
async def test_a_write_that_cannot_land_changes_nothing_and_says_why(
    tmp_path, stored, caplog
) -> None:
    path = _file(tmp_path, "false" if stored == "read only" else stored)
    before = path.read_text() if path.exists() else None
    if stored == "read only":
        path.chmod(0o400)
    with caplog.at_level(logging.WARNING):
        if stored == "not TOML":
            # What it held counts again once it is repaired, so no answer may say "still off".
            with pytest.raises(ConfigError):
                await _port(path).write(ON)
        else:
            await _port(path).write(ON)
    assert (path.read_text() if path.exists() else None) == before
    if stored == "not TOML":
        await _reads_as_nothing(path)
    else:
        assert await _port(path).read() is OFF
    assert "agy_start_connected" in caplog.text


@pytest.mark.parametrize("typed", ["on", "off", "True", "yes"])
def test_a_word_that_is_not_toml_is_refused_naming_the_key(tmp_path, typed) -> None:
    """`on` is what the row shows, so it is what a person types. It breaks the file, not the key."""
    path = _file(tmp_path, "true")
    path.write_text(path.read_text().replace("connected = true", f"connected = {typed}"))
    with pytest.raises(ConfigError, match="agy_start_connected"):
        load_config(path)
    assert "agy_start_connected" in str(describe_schema_drift(path)["detail"])


@pytest.mark.parametrize(
    "line",
    [
        "remote_control.agy_start_connected = on",
        "remote_control . 'agy_start_connected'=on",
        '"agy_start_connected" = on',
        "remote_control = { agy_start_connected = on }",
        "agy_start_connected: true",
        "agy_start_connected = 'on' # x = 1\nagy_start_connected = on",
        r'agy_start_connected = "cursor_limits_source = \q"',
        "agy_start_connected = 08:00",
        "agy_start_connected = { enabled = on }",
        "agy_start_connected = { cursor_limits_source = on }",
        "agy_start_connected.enabled = on",
        "remote_control = { hunter2 = 1, agy_start_connected = on }",
        pytest.param(
            "remote_control = { "
            + "".join(f"n{at} = 1, " for at in range(99))
            + "agy_start_connected = on }",
            id="after 99 others in one line",
        ),
        pytest.param(
            "remote_control = { x = { b = ']}, \"' }, agy_start_connected = { "
            + "".join(f"n{at} = 1, " for at in range(99))
            + "z = on } }",
            id="holding 99 others in one line",
        ),
        "remote_control = { agy_start_connected = on, cursor_limits_source = 1 }",
        "remote_control = { hunter2 = [1, 2], agy_start_connected = { enabled = on } }",
        '"agy\\u005fstart_connected" = on',
        '"agy\\U0000005fstart_connected" = on',
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_key_is_named_however_it_is_spelled(tmp_path, line, newline) -> None:
    path = _file(tmp_path, "no table")
    path.write_text(f"# first\n{line}\n{path.read_text()}", newline=newline)
    with pytest.raises(ConfigError, match="the line of agy_start_connected$"):
        load_config(path)


@pytest.mark.parametrize(
    ("value", "where"),
    [
        ("[\n  hunter2,\n]", r"\(at line \d+, column \d+\)$"),
        ('"""\nhunter2\n', r"\(at end of document\)$"),
    ],
    ids=["list", "string never closed"],
)
async def test_a_value_that_breaks_the_file_over_several_lines_says_where(
    tmp_path, value, where
) -> None:
    """The fault is then on a line without the key, so the place is all that is said (OD-48)."""
    path = _file(tmp_path, "no table")
    path.write_text(f"{path.read_text()}[remote_control]\nagy_start_connected = {value}")
    with pytest.raises(ConfigError, match=where) as refused:
        load_config(path)
    assert "hunter2" not in str(refused.value)
    await _reads_as_nothing(path)


@pytest.mark.parametrize(
    ("line", "ending"),
    [
        (b"agy_start_connected = \xff", ", the line of agy_start_connected"),
        (b'agy_start_connected = "hunter2 \xff"', ", the line of agy_start_connected"),
        (b"agy_start_connected = true\nhunter2 = \xff", "invalid start byte"),
        (
            b"agy_start_connected = on # cursor_limits_source = caf\xe9",
            ", the line of agy_start_connected",
        ),
        (
            b'cursor_limits_source = "off" # unlike agy_start_connected = true, caf\xe9',
            ", the line of cursor_limits_source",
        ),
        (
            b'agy_start_connected = "cursor_limits_source = caf\xe9"',
            ", the line of agy_start_connected",
        ),
        (
            b"agy_start_connected = 'on\\' # cursor_limits_source = \xe9",
            ", the line of agy_start_connected",
        ),
        (b'hunter2 = """\nagy_start_connected = caf\xe9"""', "invalid continuation byte"),
        (b"# agy_start_connected = false, caf\xe9", "invalid continuation byte"),
        (
            b"agy_start_connected = on, cursor_limits_source = caf\xe9",
            ", the line of agy_start_connected",
        ),
        (b"agy_start_connected = on; note = caf\xe9", ", the line of agy_start_connected"),
        (b"agy_start_connected = yes (default=caf\xe9)", ", the line of agy_start_connected"),
        (b"note = { agy_start_connected = caf\xe9 }", "invalid continuation byte"),
        (b"note = [\n  1, # agy_start_connected = caf\xe9\n]", "invalid continuation byte"),
    ],
    ids=[
        "bare",
        "in a string",
        "another line",
        "another key in the comment",
        "this key in another's comment",
        "another key in the string",
        "a literal string that ends in a backslash",
        "this key in another's long string",
        "commented out",
        "another key after a comma",
        "a note after a semicolon",
        "a note in brackets",
        "this key inside another's value",
        "this key's name inside a list",
    ],
)
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_a_byte_that_is_no_text_names_the_key_of_its_own_line(
    tmp_path, line, ending, newline
) -> None:
    path = _file(tmp_path, "no table")
    whole = path.read_bytes() + b"[remote_control]\n" + line + b"\n"
    path.write_bytes(whole.replace(b"\n", newline))
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert str(refused.value).endswith(ending)
    assert "hunter2" not in str(refused.value)


@pytest.mark.parametrize(
    "value",
    ["1" * 5000, "[" * 20000],
    ids=["a number too long to read", "a list too deep to read"],
)
async def test_what_the_parser_gives_up_on_is_refused_like_any_broken_file(tmp_path, value) -> None:
    path = _file(tmp_path, "true")
    path.write_text(path.read_text().replace("connected = true", f"connected = {value}"))
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert value[:50] not in str(refused.value)
    assert describe_schema_drift(path)["readable"] is False
    await _reads_as_nothing(path)


@pytest.mark.parametrize("value", ['"on', "", "[1"])
def test_a_last_line_without_its_end_names_the_key(tmp_path, value) -> None:
    path = _file(tmp_path, "true")
    path.write_text(path.read_text().replace("connected = true\n", f"connected = {value}"))
    with pytest.raises(ConfigError, match="the line of agy_start_connected$"):
        load_config(path)


@pytest.mark.parametrize(
    "line",
    [
        b'limits = { x = "' + b'\\"' * 200_000,
        b"limits = { " * 40_000 + b"\xff",
        b"[" * 400_000 + b"\xff",
    ],
    ids=["a string never closed", "tables in tables", "lists in lists"],
)
def test_a_long_broken_line_is_refused_at_once(tmp_path, line) -> None:
    path = _file(tmp_path, "no table")
    path.write_bytes(path.read_bytes() + line + b"\n")
    began = time.monotonic()
    with pytest.raises(ConfigError):
        load_config(path)
    assert time.monotonic() - began < 5


def test_a_broken_line_that_is_no_key_of_ours_is_not_quoted(tmp_path) -> None:
    path = _file(tmp_path, "true")
    path.write_text(path.read_text() + "hunter2 = secret # agy_start_connected = on\n")
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert "line" in str(refused.value)
    assert "hunter2" not in str(refused.value) and "secret" not in str(refused.value)
    assert "agy_start_connected" not in str(refused.value), "another key's fault"


@pytest.mark.parametrize(
    "line",
    [
        "agy_start_connected = {} # keep this off, please",
        "  agy_start_connected={}",
        "\tagy_start_connected  =  {}\t# why",
    ],
)
@pytest.mark.parametrize("ending", ["\n", "\r\n", ""], ids=["lf", "crlf", "none"])
async def test_a_write_keeps_the_rest_of_the_key_s_own_line(tmp_path, line, ending) -> None:
    path = _file(tmp_path, "no table")
    head = path.read_text() + "[remote_control]\n"
    path.write_bytes((head + line.format("false") + ending).encode())
    await _port(path).write(ON)
    assert path.read_bytes() == (head + line.format("true") + ending).encode()


@pytest.mark.parametrize("spelled", ["dotted", "inline"])
async def test_a_spelling_the_writer_does_not_know_is_refused_whole(tmp_path, spelled) -> None:
    path = _file(tmp_path, "no table")
    stated = {
        "dotted": "remote_control.agy_start_connected = true\n",
        "inline": "remote_control = { agy_start_connected = true }\n",
    }[spelled]
    path.write_text(stated + path.read_text())
    before = path.read_text()
    await _port(path).write(OFF)
    assert path.read_text() == before
    assert await _port(path).read() is ON, "the row goes on saying that it is on"


async def test_an_off_that_could_not_be_written_is_not_taken_for_one(tmp_path) -> None:
    """A file broken since still holds `true`, so no reading says that it is off."""
    path = _file(tmp_path, "true")
    path.write_text(path.read_text() + "broken = = 1\n")
    before = path.read_text()
    await _reads_as_nothing(path)
    with pytest.raises(ConfigError):
        await _port(path).write(OFF)
    assert path.read_text() == before


@pytest.mark.parametrize("stored", ["true", "false"])
async def test_a_file_that_cannot_be_written_still_reads(tmp_path, stored) -> None:
    path = _file(tmp_path, stored)
    path.chmod(0o400)
    assert load_config(path).agy_start_connected is (stored == "true")
    assert await _port(path).read() is (ON if stored == "true" else OFF)


async def test_there_is_no_third_state_to_store(tmp_path) -> None:
    path = _file(tmp_path, "true")
    assert REMOTE_CONTROL_DEFAULT.states == (ON, OFF)
    with pytest.raises(ValueError):
        await _port(path).write(RemoteControlDefault.PROVIDER_DEFAULT)
    assert await _port(path).read() is ON
