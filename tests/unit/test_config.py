"""Closed-schema and secret-separation tests."""

import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.config import (
    ConfigError,
    describe_schema_drift,
    load_config,
    load_secrets,
    read_limits_choice,
    read_permission_default,
    write_config_key,
    write_limits_key,
)


def _read_cursor_source(path: Path) -> str:
    """Cursor's switch as a limits reader sees it: `read_limits_choice` with its closed set."""
    from remote_agents.config import (
        CURSOR_LIMITS_SOURCES,
        DEFAULT_CURSOR_LIMITS_SOURCE,
        read_limits_choice,
    )

    return read_limits_choice(
        path, "cursor_limits_source", CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE
    )


def _read_opencode_source(path: Path) -> str:
    """OpenCode's switch as a limits reader sees it: `read_limits_choice` with its closed set."""
    from remote_agents.config import (
        DEFAULT_OPENCODE_LIMITS_SOURCE,
        OPENCODE_LIMITS_SOURCES,
        read_limits_choice,
    )

    return read_limits_choice(
        path, "opencode_limits_source", OPENCODE_LIMITS_SOURCES, DEFAULT_OPENCODE_LIMITS_SOURCE
    )


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


def example(tmp_path: Path) -> str:
    return f'''[paths]
dev_root = "{tmp_path}"
registry_path = "{tmp_path}/registry.yaml"
database_path = "{tmp_path}/sessions.sqlite3"

[limits]
max_label_length = 40
project_page_size = 10
activity_poll_seconds = 30
activity_quiet_polls = 3
'''


def test_load_config_accepts_closed_example(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, example(tmp_path)))

    assert config.dev_root == tmp_path.resolve()


@pytest.mark.parametrize("replacement", ["max_label_length = 41", "project_page_size = 0"])
def test_load_config_rejects_limits_outside_bounds(tmp_path: Path, replacement: str) -> None:
    invalid = example(tmp_path).replace("max_label_length = 40", replacement)

    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, invalid))


@pytest.mark.parametrize("addition", ['token = "secret"', "unknown = true"])
def test_load_config_rejects_secret_or_unknown_keys(tmp_path: Path, addition: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, example(tmp_path) + addition + "\n"))


def test_load_config_rejects_a_missing_dev_root(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, example(tmp_path).replace(str(tmp_path), "/missing", 1)))


def test_production_secrets_require_all_environment_values() -> None:
    with pytest.raises(ConfigError):
        load_secrets({}, production=True)


def test_activity_polling_limits_are_loaded_and_bounded(tmp_path: Path) -> None:
    """The one knob the activity pass still runs on, validated like every other limit.

    There were two until 2026-08-30. `activity_quiet_polls` paced the pane-digest watch and was
    retired with it; this one still paces the Codex title watch and the spool drain.
    """
    config = load_config(write_config(tmp_path, example(tmp_path)))

    assert config.activity_poll_seconds == 30


@pytest.mark.parametrize(
    "replacement",
    ("activity_poll_seconds = 4", "activity_poll_seconds = 601"),
)
def test_an_activity_limit_outside_its_bounds_is_refused(tmp_path: Path, replacement: str) -> None:
    """Five seconds is a floor on self-inflicted load; ten minutes a ceiling on staleness.

    Every pass reads a pane title per running Codex session on the same loop that long-polls
    Telegram, and an observation older than the ceiling has stopped being worth sending.
    """
    key = replacement.split(" =")[0]
    invalid = (
        example(tmp_path).replace(f"{key} = 30", replacement).replace(f"{key} = 3", replacement)
    )

    with pytest.raises(ConfigError) as refusal:
        load_config(write_config(tmp_path, invalid))

    assert key in str(refusal.value)


def test_an_absent_activity_limit_is_refused_by_the_exact_key_schema(tmp_path: Path) -> None:
    """The schema is exact, so a config written before these knobs existed fails loudly.

    Defaulting a missing limit would leave the operator's file silently disagreeing with the
    service it configures, which is what an exact-key schema exists to prevent.
    """
    without = example(tmp_path).replace("activity_poll_seconds = 30\n", "")

    with pytest.raises(ConfigError) as refusal:
        load_config(write_config(tmp_path, without))

    assert "activity_poll_seconds" in str(refusal.value)


def test_the_shipped_example_config_carries_the_activity_limit_and_not_the_retired_one() -> None:
    """The README installs from this file, so a knob absent here is a broken first run.

    Both directions, because a retired key is not merely unneeded in a fresh file -- writing one
    would manufacture on a new host exactly the drift the retirement exists to absorb on old
    ones, and it would be tolerated silently, so nothing else would object.
    """
    shipped = Path("config/remote-agents.example.toml").read_text(encoding="utf-8")

    assert "activity_poll_seconds" in shipped
    assert "activity_quiet_polls" not in shipped


def test_the_shipped_example_config_satisfies_the_schema_the_code_requires() -> None:
    """Pin the example against the schema itself, not against a key name.

    The test above names `activity_poll_seconds` because it was once missing. That check cannot
    fail for the *next* key, which is the whole failure mode BL-029 exists to close: the example
    config drifts from the code, the README installs from the example, and the first run
    crash-loops. Loading it is the strongest available statement -- it exercises every rule
    `load_config` enforces, so a schema change that the example does not follow fails here
    rather than on someone's host.
    """
    from remote_agents.config import describe_schema_drift

    drift = describe_schema_drift(Path("config/remote-agents.example.toml"))

    # The shipped example points at paths that exist only on the owner's machine, so a full
    # load legitimately fails on `paths.dev_root`. What must hold is that the *key sets* agree
    # with the schema -- that is the drift class this closes.
    unknown, missing = drift["unknown"], drift["missing"]
    assert unknown == [], f"example config carries keys the code rejects: {unknown}"
    assert missing == [], f"example config lacks keys the code requires: {missing}"


def test_a_config_that_is_not_utf8_is_diagnosed_rather_than_a_decode_traceback(tmp_path) -> None:
    """`UnicodeDecodeError` is a `ValueError`, so an `OSError` handler does not catch it.

    A truncated or wrongly-encoded config is a real deploy fault -- it crash-loops `serve`
    like any other unusable config -- and it was the one shape that came out of both readers
    as a raw decode traceback instead of the diagnosis every other malformed config gets.
    Found by the Stage 2 gate evaluator.
    """
    from remote_agents.config import describe_schema_drift

    corrupt = tmp_path / "config.toml"
    corrupt.write_bytes(b'[paths]\ndev_root = "\xff\xfe not utf-8"\n')

    # The reporting path answers rather than raising, which is its whole contract.
    drift = describe_schema_drift(corrupt)
    assert drift["readable"] is False
    assert "cannot read configuration" in drift["detail"]

    # And the loading path raises the project's own error rather than a decode error.
    with pytest.raises(ConfigError) as refusal:
        load_config(corrupt)
    assert "cannot read configuration" in str(refusal.value)


# --- the owner-declared Claude context ceiling --------------------------------------------


def test_a_config_without_the_ceiling_loads_and_takes_the_default(tmp_path: Path) -> None:
    """Optional in practice, not merely in intention -- and this is the deployed shape.

    Every other key in this section is required, and deliberately: `_require_exact_keys` refuses
    a missing one so an operator's file cannot silently disagree with the service. This one is
    the exception, because it is a *declaration* rather than a knob -- a host that has never
    stated a ceiling has an honest default, whereas a host that has never stated a poll interval
    has a bug. The config already deployed on this machine carries no such key and must keep
    loading unedited.
    """
    config = load_config(write_config(tmp_path, example(tmp_path)))

    assert config.claude_context_window == 1_000_000


def test_a_stated_ceiling_is_used_rather_than_the_default(tmp_path: Path) -> None:
    """DEC-061: a reader may not invent a ceiling, so the owner states one where they can see it."""
    stated = example(tmp_path) + "claude_context_window = 200000\n"

    assert load_config(write_config(tmp_path, stated)).claude_context_window == 200_000


@pytest.mark.parametrize("value", ["999", "20000001", "0", "-1"])
def test_a_ceiling_outside_the_bound_is_refused_by_name(tmp_path: Path, value: str) -> None:
    """Refused by name, because a silently clamped ceiling renders a confidently wrong percent.

    The bound is wide on purpose -- it is not this project's business which model the owner
    runs -- but it is not unbounded: a zero would divide, and a value that could only be a typo
    should fail at load rather than paint a 0% gauge on every row.
    """
    body = example(tmp_path) + f"claude_context_window = {value}\n"

    with pytest.raises(ConfigError) as refusal:
        load_config(write_config(tmp_path, body))

    assert "claude_context_window" in str(refusal.value)


def test_an_absent_ceiling_is_not_reported_as_schema_drift(tmp_path: Path) -> None:
    """`doctor` runs against the config that is deployed, which does not carry this key.

    Reporting it as `missing` would tell every existing host it has drifted from a schema it
    satisfies -- the same false alarm an exact-key schema exists to avoid in the other
    direction.
    """
    from remote_agents.config import describe_schema_drift

    drift = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert drift["missing"] == []
    assert drift["unknown"] == []


def test_a_stated_ceiling_is_not_reported_as_an_unknown_key(tmp_path: Path) -> None:
    from remote_agents.config import describe_schema_drift

    body = example(tmp_path) + "claude_context_window = 1000000\n"

    drift = describe_schema_drift(write_config(tmp_path, body))

    assert drift["unknown"] == []
    assert drift["missing"] == []


def test_the_shipped_example_documents_the_ceiling_as_the_owners_statement() -> None:
    """The owner has to be able to find and correct it, which is what makes it not an inference.

    DEC-061 forbids a reader inventing a number a provider does not publish. Claude publishes no
    context ceiling anywhere a third party can read, so the only honest way to render a
    percentage is for the owner to state the ceiling somewhere they can see it is theirs.
    """
    shipped = Path("config/remote-agents.example.toml").read_text(encoding="utf-8")

    assert "claude_context_window" in shipped
    assert "1000000" in shipped.replace("_", "")


def test_a_generated_config_states_the_ceiling_and_says_it_is_the_owners(tmp_path: Path) -> None:
    """`render_config` is what a real host gets; the shipped example is explicitly not.

    Its own docstring says so -- "Rendered, never copied" -- because the example spells out one
    developer's paths and cannot load anywhere else. So a comment that lives only in the example
    reaches nobody the onboarding path onboards, and every newly created host would inherit an
    undocumented default silently. That is the same failure this key exists to prevent, moved
    from an already-deployed config to a freshly generated one. Raised by this task's Tier-1
    review.
    """
    from remote_agents.config import render_config

    rendered = render_config(
        dev_root=tmp_path,
        registry_path=tmp_path / "registry.yaml",
        database_path=tmp_path / "sessions.sqlite3",
    )

    assert "claude_context_window = 1000000" in rendered
    assert "your statement" in rendered.lower()
    # And it still loads, which is the promise `render_config` exists to keep.
    assert load_config(write_config(tmp_path, rendered)).claude_context_window == 1_000_000


def test_a_generated_config_carries_a_ceiling_the_caller_states(tmp_path: Path) -> None:
    """The renderer's optional-key tolerance must compose with a value, not only with absence."""
    from remote_agents.config import DEFAULT_LIMITS, render_config

    rendered = render_config(
        dev_root=tmp_path,
        registry_path=tmp_path / "registry.yaml",
        database_path=tmp_path / "sessions.sqlite3",
        limits={**DEFAULT_LIMITS, "claude_context_window": 500_000},
    )

    assert load_config(write_config(tmp_path, rendered)).claude_context_window == 500_000


def test_doctor_says_which_ceiling_is_in_force_and_whether_it_was_stated(tmp_path: Path) -> None:
    """The third of the three things the owner has to spot a wrong ceiling from.

    The comment covers a config being written; `doctor` covers one already deployed, which is
    every host that predates this key and will never be regenerated. Without it a wrong or
    defaulted ceiling is discoverable only by reading source.
    """
    from remote_agents.config import describe_schema_drift

    silent = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert silent["claude_context_window"] == 1_000_000
    assert silent["claude_context_window_stated"] is False

    body = example(tmp_path) + "claude_context_window = 200000\n"
    stated = describe_schema_drift(write_config(tmp_path, body))

    assert stated["claude_context_window"] == 200_000
    assert stated["claude_context_window_stated"] is True


def test_the_ceiling_is_the_one_field_a_caller_may_omit() -> None:
    """Optional on the type as well as in the file, and the two must not disagree.

    `AppConfig` is constructed directly by composition tests that have no opinion about a
    context ceiling. Making this field required turned two of them into `TypeError`s -- which is
    the right signal for a knob and the wrong one for a declaration whose absence is a legal,
    named state.
    """
    from pathlib import Path as _Path

    from remote_agents.config import DEFAULT_CLAUDE_CONTEXT_WINDOW, AppConfig

    config = AppConfig(_Path("/dev"), _Path("/r.yaml"), _Path("/s.sqlite3"), 40, 10, 30)

    assert config.claude_context_window == DEFAULT_CLAUDE_CONTEXT_WINDOW


def test_a_deployed_config_still_carrying_the_retired_key_loads_and_ignores_it(
    tmp_path: Path,
) -> None:
    """DEC-051's shape, applied to a config key: retired, tolerated, never required.

    `_require_exact_keys` refuses unknown *and* missing keys, so deleting `activity_quiet_polls`
    from the schema would make every config already on an operator's host fail to load --
    `ConfigError: limits has unknown or missing keys`. That is a schema change breaking the
    hosts it was written for, from a service whose whole start-up depends on it. The key
    therefore moves to a retired set rather than disappearing, exactly as `SessionEnd` moved to
    `RETIRED_EVENTS` when it stopped being installed.
    """
    carried = example(tmp_path)
    assert "activity_quiet_polls = 3" in carried, "the fixture must still carry the retired key"

    config = load_config(write_config(tmp_path, carried))

    assert config.dev_root == tmp_path.resolve()
    assert not hasattr(config, "activity_quiet_polls"), (
        "the value is ignored, not read; a field would invite a caller to use a dead knob"
    )


def test_a_config_written_without_the_retired_key_loads_too(tmp_path: Path) -> None:
    """The other direction: retired means not required, so a freshly generated file is legal."""
    without = example(tmp_path).replace("activity_quiet_polls = 3\n", "")
    assert "activity_quiet_polls" not in without

    config = load_config(write_config(tmp_path, without))

    assert config.activity_poll_seconds == 30


def test_a_retired_key_is_drift_in_neither_direction(tmp_path: Path) -> None:
    """`doctor` must call neither its presence unknown nor its absence missing.

    Either verdict would send an operator to edit a file that is already correct -- and the
    presence verdict would do it on every host that has not been rewritten, which is all of
    them.
    """
    from remote_agents.config import describe_schema_drift

    carried = describe_schema_drift(write_config(tmp_path, example(tmp_path)))
    without = describe_schema_drift(
        write_config(tmp_path, example(tmp_path).replace("activity_quiet_polls = 3\n", ""))
    )

    assert carried["unknown"] == [] and carried["missing"] == []
    assert without["unknown"] == [] and without["missing"] == []


def test_a_genuinely_unknown_key_is_still_refused_by_name(tmp_path: Path) -> None:
    """Tolerating one retired key must not become tolerating anything.

    The retired set is a named, closed set of exactly what this project used to require. A
    schema that had simply stopped checking would pass this file too, and nothing else in the
    suite distinguishes the two.
    """
    invented = example(tmp_path).replace(
        "activity_poll_seconds = 30", "activity_poll_seconds = 30\nactivity_quiet_pols = 3"
    )

    with pytest.raises(ConfigError) as refusal:
        load_config(write_config(tmp_path, invented))

    assert "activity_quiet_pols" in str(refusal.value)


# --- the switch that says where Claude's limits come from ---------------------------------


def limits_source_body(tmp_path: Path) -> str:
    """A file with everything the writer must leave alone: comments, odd spacing, no final newline.

    Every line but the one the writer owns is a trap: a trailing comment on a key line, a
    tab-indented key, a comment inside the section, a header with a comment, and a file that
    does not end in a newline. The writer's contract is to change one line and nothing else.
    """
    return f'''# a comment before anything
[paths]
dev_root = "{tmp_path}"
registry_path = "{tmp_path}/registry.yaml"   # trailing comment
database_path = "{tmp_path}/sessions.sqlite3"

[limits]   # the section the writer edits
max_label_length=40
\tproject_page_size = 10

# a comment inside the section
activity_poll_seconds   =   30
claude_limits_source = "status-line"
# a trailing comment, and no trailing newline after the last line
claude_context_window = 200000'''


def everything_but(text: str, key: str) -> list[str]:
    return [line for line in text.split("\n") if not line.lstrip().startswith(f"{key} ")]


def test_claude_limits_source_defaults_to_the_status_line_hop(tmp_path: Path) -> None:
    """Absent means the old boundary: the hop, no credential read, no outbound call (DEC-061)."""
    config = load_config(write_config(tmp_path, example(tmp_path)))

    assert config.claude_limits_source == "status-line"


@pytest.mark.parametrize("value", ["status-line", "usage-api"])
def test_claude_limits_source_loads_each_legal_value(tmp_path: Path, value: str) -> None:
    body = example(tmp_path) + f'claude_limits_source = "{value}"\n'

    assert load_config(write_config(tmp_path, body)).claude_limits_source == value


@pytest.mark.parametrize("value", ['"api"', '"Status-Line"', '""', "1", "true"])
def test_claude_limits_source_refuses_anything_else_by_name(tmp_path: Path, value: str) -> None:
    """A closed set, refused by name, so a typo cannot silently fall back to either reading."""
    body = example(tmp_path) + f"claude_limits_source = {value}\n"

    with pytest.raises(ConfigError) as refusal:
        load_config(write_config(tmp_path, body))

    message = str(refusal.value)
    assert "limits.claude_limits_source" in message
    assert "status-line" in message and "usage-api" in message


def test_claude_limits_source_is_exposed_as_a_closed_set(tmp_path: Path) -> None:
    from remote_agents.config import CLAUDE_LIMITS_SOURCES, DEFAULT_CLAUDE_LIMITS_SOURCE

    assert CLAUDE_LIMITS_SOURCES == ("status-line", "usage-api")
    assert DEFAULT_CLAUDE_LIMITS_SOURCE == "status-line"
    assert DEFAULT_CLAUDE_LIMITS_SOURCE in CLAUDE_LIMITS_SOURCES


def test_claude_limits_source_absent_from_a_pre_0_42_file_is_not_drift(tmp_path: Path) -> None:
    """DEC-058: a config lacking the new key is not drift and not ill health."""
    from remote_agents.config import describe_schema_drift

    drift = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert drift["missing"] == []
    assert drift["unknown"] == []
    assert drift["claude_limits_source"] == "status-line"


def test_claude_limits_source_drift_report_carries_the_effective_value(tmp_path: Path) -> None:
    from remote_agents.config import describe_schema_drift

    body = example(tmp_path) + 'claude_limits_source = "usage-api"\n'

    drift = describe_schema_drift(write_config(tmp_path, body))

    assert drift["unknown"] == [] and drift["missing"] == []
    assert drift["claude_limits_source"] == "usage-api"


def test_write_limits_key_flips_claude_limits_source_and_changes_no_other_byte(
    tmp_path: Path,
) -> None:
    """One line changes; every other byte -- comments, spacing, the missing final newline -- stays.

    Flipped twice, because a writer that re-renders the whole file would pass a one-way check
    trivially (it writes what the renderer writes) and would have thrown the owner's comments
    away doing it.
    """
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")
    assert not before.endswith("\n")

    write_limits_key(path, "claude_limits_source", "usage-api")
    flipped = path.read_text(encoding="utf-8")
    assert load_config(path).claude_limits_source == "usage-api"
    assert everything_but(flipped, "claude_limits_source") == everything_but(
        before, "claude_limits_source"
    )
    assert not flipped.endswith("\n")

    write_limits_key(path, "claude_limits_source", "status-line")
    restored = path.read_text(encoding="utf-8")
    assert load_config(path).claude_limits_source == "status-line"
    assert restored == before


def test_write_limits_key_adds_claude_limits_source_when_the_file_lacks_it(
    tmp_path: Path,
) -> None:
    """The deployed shape has no such line; the writer appends one to `[limits]`, nowhere else."""
    from remote_agents.config import write_limits_key

    body = limits_source_body(tmp_path).replace('claude_limits_source = "status-line"\n', "")
    assert "claude_limits_source" not in body
    path = write_config(tmp_path, body)

    write_limits_key(path, "claude_limits_source", "usage-api")

    after = path.read_text(encoding="utf-8")
    assert load_config(path).claude_limits_source == "usage-api"
    assert everything_but(after, "claude_limits_source") == everything_but(
        body, "claude_limits_source"
    )
    assert after.count("claude_limits_source") == 1
    assert after.index("[limits]") < after.index("claude_limits_source")
    assert not after.endswith("\n")


def test_write_limits_key_writes_claude_limits_source_through_a_symlink(tmp_path: Path) -> None:
    """A symlinked config is written through, not replaced with a regular file.

    An operator who keeps their config in a dotfiles tree and links it into place would
    otherwise find the link silently severed by a Settings row.
    """
    from remote_agents.config import write_limits_key

    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text(limits_source_body(tmp_path), encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)

    write_limits_key(link, "claude_limits_source", "usage-api")

    assert link.is_symlink()
    assert link.resolve() == real.resolve()
    assert 'claude_limits_source = "usage-api"' in real.read_text(encoding="utf-8")
    assert load_config(real).claude_limits_source == "usage-api"


@pytest.mark.parametrize("mode", [0o644, 0o600, 0o640])
def test_write_limits_key_preserves_the_mode_when_flipping_claude_limits_source(
    tmp_path: Path, mode: int
) -> None:
    """The temporary is born 0600; the file keeps whatever mode the operator gave it."""
    import stat

    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    path.chmod(mode)

    write_limits_key(path, "claude_limits_source", "usage-api")

    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert [child.name for child in tmp_path.iterdir() if child.name.endswith(".tmp")] == []


def test_write_limits_key_refuses_a_read_only_config(tmp_path: Path) -> None:
    """The write replaces the file through its folder, so it must honour the file's own mark."""
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    path.chmod(0o444)
    before = path.read_bytes()

    with pytest.raises(ConfigError, match="read-only"):
        write_limits_key(path, "claude_limits_source", "usage-api")

    assert path.read_bytes() == before
    assert [child.name for child in tmp_path.iterdir() if child.name.endswith(".tmp")] == []


def test_write_limits_key_refuses_a_claude_limits_source_outside_the_set(tmp_path: Path) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError) as refusal:
        write_limits_key(path, "claude_limits_source", "api")

    assert "claude_limits_source" in str(refusal.value)
    assert path.read_bytes() == before


def test_write_limits_key_refuses_a_key_outside_the_schema(tmp_path: Path) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    for key in ("bot_token", "activity_quiet_polls", "dev_root", "claude_limits_sources"):
        with pytest.raises(ConfigError) as refusal:
            write_limits_key(path, key, "status-line")
        assert key in str(refusal.value)

    assert path.read_bytes() == before


def test_write_limits_key_refuses_a_file_it_cannot_flip_claude_limits_source_in(
    tmp_path: Path,
) -> None:
    """No `[limits]` section, or no parse at all: refuse, and leave the file exactly as it was."""
    from remote_agents.config import write_limits_key

    for body in ("[paths]\nnothing = 1\n", "[limits\nbroken = \n", ""):
        path = write_config(tmp_path, body)
        with pytest.raises(ConfigError):
            write_limits_key(path, "claude_limits_source", "usage-api")
        assert path.read_text(encoding="utf-8") == body

    with pytest.raises(ConfigError):
        write_limits_key(tmp_path / "absent.toml", "claude_limits_source", "usage-api")
    assert not (tmp_path / "absent.toml").exists()


def test_write_limits_key_also_writes_an_integer_limit_beside_claude_limits_source(
    tmp_path: Path,
) -> None:
    """The writer is keyed, not special-cased: the ceiling goes through the same one line."""
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_limits_key(path, "claude_context_window", 500_000)

    after = path.read_text(encoding="utf-8")
    assert load_config(path).claude_context_window == 500_000
    assert everything_but(after, "claude_context_window") == everything_but(
        before, "claude_context_window"
    )


def test_a_generated_config_writes_claude_limits_source_live_and_says_what_usage_api_grants(
    tmp_path: Path,
) -> None:
    """Live at its default, unlike the ceiling: writing it stamps nothing on the owner.

    The comment is the consent text. `usage-api` reads a credential file and makes an outbound
    call the service otherwise never makes, and the only place a new host learns that is here.
    """
    from remote_agents.config import render_config

    rendered = render_config(
        dev_root=tmp_path,
        registry_path=tmp_path / "registry.yaml",
        database_path=tmp_path / "sessions.sqlite3",
    )

    assert 'claude_limits_source = "status-line"' in rendered
    assert "# claude_limits_source" not in rendered
    assert "usage-api" in rendered
    # The rendered comment names the credential file and the endpoint by description, not by
    # literal: the literals live in `adapters.agents.claude.usage_api` alone, and the Stage 3
    # gate greps `src/` for them. The shipped example, under `config/`, spells them out.
    assert "credential file" in rendered
    assert "usage endpoint" in rendered
    assert load_config(write_config(tmp_path, rendered)).claude_limits_source == "status-line"


def test_a_generated_config_carries_the_claude_limits_source_a_caller_chose(
    tmp_path: Path,
) -> None:
    from remote_agents.config import DEFAULT_LIMITS, render_config

    rendered = render_config(
        dev_root=tmp_path,
        registry_path=tmp_path / "registry.yaml",
        database_path=tmp_path / "sessions.sqlite3",
        limits={**DEFAULT_LIMITS, "claude_limits_source": "usage-api"},
    )

    assert load_config(write_config(tmp_path, rendered)).claude_limits_source == "usage-api"

    with pytest.raises(ConfigError):
        render_config(
            dev_root=tmp_path,
            registry_path=tmp_path / "registry.yaml",
            database_path=tmp_path / "sessions.sqlite3",
            limits={**DEFAULT_LIMITS, "claude_limits_source": "api"},
        )


def test_the_shipped_example_carries_claude_limits_source_at_its_default() -> None:
    from remote_agents.config import describe_schema_drift

    shipped = Path("config/remote-agents.example.toml").read_text(encoding="utf-8")
    drift = describe_schema_drift(Path("config/remote-agents.example.toml"))

    assert 'claude_limits_source = "status-line"' in shipped
    assert ".credentials.json" in shipped
    assert drift["unknown"] == [] and drift["missing"] == []


def test_write_limits_key_refuses_when_the_file_changed_since_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-edit landing while the flip is computed is kept; the flip is refused.

    The hook installer's `_refuse_if_changed_since_it_was_read` exists for this file class,
    and the config writer had no equivalent: the concurrent edit's bytes were replaced by the
    stale text the flip was computed against.
    """
    from remote_agents import config as config_module
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, example(tmp_path))
    original = config_module._replace_limits_line

    def edit_underneath(text: str, key: str, line: str) -> str:
        concurrent = path.read_text(encoding="utf-8").replace(
            "max_label_length = 40", "max_label_length = 99"
        )
        path.write_text(concurrent, encoding="utf-8")
        return original(text, key, line)

    monkeypatch.setattr(config_module, "_replace_limits_line", edit_underneath)

    with pytest.raises(ConfigError, match="changed since it was read"):
        write_limits_key(path, "claude_limits_source", "usage-api")

    assert "max_label_length = 99" in path.read_text(encoding="utf-8")
    assert "claude_limits_source" not in path.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".config.toml.*.tmp")), "the temporary was collected"


def test_the_selector_literal_for_claude_limits_source_is_in_the_closed_set() -> None:
    """`limits_source.py` may not import this module, so its one literal is pinned here."""
    from remote_agents.adapters.agents.claude.limits_source import USAGE_API
    from remote_agents.config import CLAUDE_LIMITS_SOURCES

    assert USAGE_API in CLAUDE_LIMITS_SOURCES


def test_resume_after_limit_defaults_to_on_when_absent(tmp_path: Path) -> None:
    """Absent means on: the owner asked for "carry on" after a lift unless they switch it off."""
    from remote_agents.config import read_resume_after_limit

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).resume_after_limit is True
    assert read_resume_after_limit(path) is True
    assert read_resume_after_limit(tmp_path / "absent.toml") is True


@pytest.mark.parametrize("value", ["1", '"false"', '"true"', "0"])
def test_resume_after_limit_refuses_anything_but_a_bool_by_name(tmp_path: Path, value: str) -> None:
    """The loader refuses a non-bool; the fresh reader falls back to the default instead."""
    from remote_agents.config import read_resume_after_limit

    path = write_config(tmp_path, example(tmp_path) + f"resume_after_limit = {value}\n")

    with pytest.raises(ConfigError, match="limits.resume_after_limit"):
        load_config(path)
    assert read_resume_after_limit(path) is True


def test_resume_after_limit_round_trips_false_and_true_and_changes_no_other_byte(
    tmp_path: Path,
) -> None:
    from remote_agents.config import read_resume_after_limit, write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_limits_key(path, "resume_after_limit", False)
    off = path.read_text(encoding="utf-8")
    assert "resume_after_limit = false" in off
    assert load_config(path).resume_after_limit is False
    assert read_resume_after_limit(path) is False
    assert everything_but(off, "resume_after_limit") == everything_but(before, "resume_after_limit")
    assert not off.endswith("\n")

    write_limits_key(path, "resume_after_limit", True)
    on = path.read_text(encoding="utf-8")
    assert "resume_after_limit = true" in on
    assert load_config(path).resume_after_limit is True
    assert read_resume_after_limit(path) is True
    assert on.count("resume_after_limit =") == 1


def test_resume_after_limit_is_written_through_a_symlink(tmp_path: Path) -> None:
    from remote_agents.config import read_resume_after_limit, write_limits_key

    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text(limits_source_body(tmp_path), encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)

    write_limits_key(link, "resume_after_limit", False)

    assert link.is_symlink()
    assert "resume_after_limit = false" in real.read_text(encoding="utf-8")
    assert read_resume_after_limit(link) is False


@pytest.mark.parametrize("value", [1, 0, "false", "true", None])
def test_resume_after_limit_writer_refuses_a_non_bool(tmp_path: Path, value: object) -> None:
    """`True` is an `int` and `1` is not a `bool`: neither may pass for the other."""
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match="resume_after_limit"):
        write_limits_key(path, "resume_after_limit", value)  # type: ignore[arg-type]

    assert path.read_bytes() == before


def test_an_integer_limit_still_refuses_a_bool(tmp_path: Path) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))

    with pytest.raises(ConfigError, match="claude_context_window"):
        write_limits_key(path, "claude_context_window", True)


def test_resume_after_limit_write_refused_when_the_file_changed_since_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents import config as config_module
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, example(tmp_path))
    original = config_module._replace_limits_line

    def edit_underneath(text: str, key: str, line: str) -> str:
        concurrent = path.read_text(encoding="utf-8").replace(
            "max_label_length = 40", "max_label_length = 99"
        )
        path.write_text(concurrent, encoding="utf-8")
        return original(text, key, line)

    monkeypatch.setattr(config_module, "_replace_limits_line", edit_underneath)

    with pytest.raises(ConfigError, match="changed since it was read"):
        write_limits_key(path, "resume_after_limit", False)

    assert "max_label_length = 99" in path.read_text(encoding="utf-8")
    assert "resume_after_limit =" not in path.read_text(encoding="utf-8")


def test_resume_after_limit_absent_is_not_drift(tmp_path: Path) -> None:
    """DEC-058: a config written before the key existed is not drift."""
    from remote_agents.config import describe_schema_drift

    drift = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert drift["missing"] == [] and drift["unknown"] == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("this is not toml [[[", False),
        ('[limits]\nresume_after_limit = "false"\n', False),
        ("[limits]\nresume_after_limit = 0\n", False),
        ("[paths]\nnothing = 1\n", False),
        ("[limits]\nmax_label_length = 40\n", True),
        ("[limits]\nresume_after_limit = false\n", False),
        ("[limits]\nresume_after_limit = true\n", True),
    ],
)
def test_the_service_s_read_of_the_switch_fails_toward_off(
    tmp_path: Path, body: str, expected: bool
) -> None:
    """The service types on this answer, so a doubt is off; only a well-formed file saying
    nothing about the key takes the default."""
    from remote_agents.config import read_resume_after_limit

    path = write_config(tmp_path, body)

    assert read_resume_after_limit(path, when_unsure=False) is expected
    assert read_resume_after_limit(tmp_path / "absent.toml", when_unsure=False) is False


def test_a_generated_config_refuses_a_bool_for_an_integer_limit(tmp_path: Path) -> None:
    from remote_agents.config import DEFAULT_LIMITS, render_config

    with pytest.raises(ConfigError, match="activity_poll_seconds"):
        render_config(
            dev_root=tmp_path,
            registry_path=tmp_path / "registry.yaml",
            database_path=tmp_path / "sessions.sqlite3",
            limits={**DEFAULT_LIMITS, "activity_poll_seconds": True},
        )


# --- whether an early limits reset is told, and for how long --------------------------------


def test_early_reset_notice_defaults_to_one_hour(tmp_path: Path) -> None:
    """Told by default, as before the owner could choose (DEC-058: absent is not drift)."""
    from remote_agents.config import describe_schema_drift, read_early_reset_notice

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).early_reset_notice == "1h"
    assert read_early_reset_notice(path) == "1h"
    assert describe_schema_drift(path)["missing"] == []


@pytest.mark.parametrize("value", ["off", "1h", "6h"])
def test_early_reset_notice_loads_each_legal_value(tmp_path: Path, value: str) -> None:
    from remote_agents.config import read_early_reset_notice

    path = write_config(tmp_path, example(tmp_path) + f'early_reset_notice = "{value}"\n')

    assert load_config(path).early_reset_notice == value
    assert read_early_reset_notice(path) == value


@pytest.mark.parametrize("value", ['"2h"', '"OFF"', '""', "1", "true"])
def test_early_reset_notice_refuses_anything_else_by_name(tmp_path: Path, value: str) -> None:
    """The loader refuses a value outside the set; the fresh reader answers the default."""
    from remote_agents.config import read_early_reset_notice

    path = write_config(tmp_path, example(tmp_path) + f"early_reset_notice = {value}\n")

    with pytest.raises(ConfigError) as refusal:
        load_config(path)

    assert "limits.early_reset_notice" in str(refusal.value)
    assert read_early_reset_notice(path) == "1h"


def test_early_reset_notice_reads_the_default_from_a_file_it_cannot_read(tmp_path: Path) -> None:
    from remote_agents.config import read_early_reset_notice

    assert read_early_reset_notice(tmp_path / "absent.toml") == "1h"
    assert read_early_reset_notice(write_config(tmp_path, "not toml [[[")) == "1h"


def test_write_limits_key_sets_early_reset_notice_and_changes_no_other_byte(
    tmp_path: Path,
) -> None:
    from remote_agents.config import read_early_reset_notice, write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_limits_key(path, "early_reset_notice", "off")
    after = path.read_text(encoding="utf-8")

    assert 'early_reset_notice = "off"' in after
    assert read_early_reset_notice(path) == "off"
    assert everything_but(after, "early_reset_notice") == everything_but(
        before, "early_reset_notice"
    )
    with pytest.raises(ConfigError):
        write_limits_key(path, "early_reset_notice", "2h")


# --- the switch that says whether Cursor's limits are read at all ---------------------------


def test_cursor_limits_source_defaults_to_off(tmp_path: Path) -> None:
    """Absent means the old boundary: no credential read, no outbound call (DEC-061/087)."""

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).cursor_limits_source == "off"
    assert _read_cursor_source(path) == "off"


@pytest.mark.parametrize("value", ["off", "usage-api"])
def test_cursor_limits_source_loads_each_legal_value(tmp_path: Path, value: str) -> None:

    path = write_config(tmp_path, example(tmp_path) + f'cursor_limits_source = "{value}"\n')

    assert load_config(path).cursor_limits_source == value
    assert _read_cursor_source(path) == value


@pytest.mark.parametrize("value", ['"api"', '"Usage-Api"', '"status-line"', '""', "1", "true"])
def test_cursor_limits_source_refuses_anything_else_by_name(tmp_path: Path, value: str) -> None:
    """The loader refuses a value outside the set; the fresh reader answers off instead."""

    path = write_config(tmp_path, example(tmp_path) + f"cursor_limits_source = {value}\n")

    with pytest.raises(ConfigError) as refusal:
        load_config(path)

    message = str(refusal.value)
    assert "limits.cursor_limits_source" in message
    assert '"off"' in message and '"usage-api"' in message
    assert _read_cursor_source(path) == "off"


def test_cursor_limits_source_is_exposed_as_a_closed_set() -> None:
    from remote_agents.config import CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE

    assert CURSOR_LIMITS_SOURCES == ("off", "usage-api")
    assert DEFAULT_CURSOR_LIMITS_SOURCE == "off"


def test_cursor_limits_source_reads_off_from_a_file_it_cannot_read(tmp_path: Path) -> None:
    """Total, and failing toward no call: a broken file never starts a credential read."""

    assert _read_cursor_source(tmp_path / "absent.toml") == "off"
    assert _read_cursor_source(write_config(tmp_path, "not toml [[[")) == "off"
    no_table = write_config(tmp_path, 'limits = "usage-api"\n')
    assert _read_cursor_source(no_table) == "off"


def test_cursor_limits_source_absent_from_a_deployed_file_is_not_drift(tmp_path: Path) -> None:
    """DEC-058: a config lacking the new key is not drift and not ill health."""
    from remote_agents.config import describe_schema_drift

    drift = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert drift["missing"] == []
    assert drift["unknown"] == []


def test_write_limits_key_flips_cursor_limits_source_and_changes_no_other_byte(
    tmp_path: Path,
) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_limits_key(path, "cursor_limits_source", "usage-api")
    on = path.read_text(encoding="utf-8")
    assert 'cursor_limits_source = "usage-api"' in on
    assert load_config(path).cursor_limits_source == "usage-api"
    assert _read_cursor_source(path) == "usage-api"
    assert everything_but(on, "cursor_limits_source") == everything_but(
        before, "cursor_limits_source"
    )
    assert load_config(path).claude_limits_source == "status-line", "Claude's switch is untouched"

    write_limits_key(path, "cursor_limits_source", "off")
    off = path.read_text(encoding="utf-8")
    assert 'cursor_limits_source = "off"' in off
    assert off.count("cursor_limits_source =") == 1
    assert _read_cursor_source(path) == "off"


@pytest.mark.parametrize("value", ["api", "status-line", "", True, 1])
def test_write_limits_key_refuses_a_cursor_limits_source_outside_the_set(
    tmp_path: Path, value: object
) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match="limits.cursor_limits_source"):
        write_limits_key(path, "cursor_limits_source", value)  # type: ignore[arg-type]

    assert path.read_bytes() == before


def test_a_generated_config_carries_the_cursor_limits_source_a_caller_chose(
    tmp_path: Path,
) -> None:
    from remote_agents.config import DEFAULT_LIMITS, render_config

    paths = {
        "dev_root": tmp_path,
        "registry_path": tmp_path / "registry.yaml",
        "database_path": tmp_path / "sessions.sqlite3",
    }
    assert "cursor_limits_source" not in render_config(**paths), "absent is off; nothing to write"

    rendered = render_config(
        **paths, limits={**DEFAULT_LIMITS, "cursor_limits_source": "usage-api"}
    )
    assert load_config(write_config(tmp_path, rendered)).cursor_limits_source == "usage-api"

    with pytest.raises(ConfigError, match="limits.cursor_limits_source"):
        render_config(**paths, limits={**DEFAULT_LIMITS, "cursor_limits_source": "api"})


def test_the_selector_literal_for_cursor_limits_source_is_in_the_closed_set() -> None:
    """`cursor/limits_source.py` may not import this module, so its one literal is pinned here."""
    from remote_agents.adapters.agents.cursor.limits_source import USAGE_API
    from remote_agents.config import CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE

    assert USAGE_API in CURSOR_LIMITS_SOURCES
    assert USAGE_API != DEFAULT_CURSOR_LIMITS_SOURCE


# --- the switch that says whether OpenCode's account limits are read at all ----------------


def test_opencode_limits_source_defaults_to_off(tmp_path: Path) -> None:

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).opencode_limits_source == "off"
    assert _read_opencode_source(path) == "off"


@pytest.mark.parametrize("value", ["off", "usage-api"])
def test_opencode_limits_source_loads_each_legal_value(tmp_path: Path, value: str) -> None:

    path = write_config(tmp_path, example(tmp_path) + f'opencode_limits_source = "{value}"\n')

    assert load_config(path).opencode_limits_source == value
    assert _read_opencode_source(path) == value


@pytest.mark.parametrize(
    "value",
    ['"api"', '"Usage-Api"', '"status-line"', '""', "1", "true", '"ollama"', '"Ollama-Cloud"'],
)
def test_opencode_limits_source_refuses_anything_else_by_name(tmp_path: Path, value: str) -> None:

    path = write_config(tmp_path, example(tmp_path) + f"opencode_limits_source = {value}\n")

    with pytest.raises(ConfigError) as refusal:
        load_config(path)

    message = str(refusal.value)
    assert "limits.opencode_limits_source" in message
    assert '"off" or "usage-api"' in message
    assert _read_opencode_source(path) == "off"


def test_opencode_limits_source_is_exposed_as_a_closed_set() -> None:
    from remote_agents.config import DEFAULT_OPENCODE_LIMITS_SOURCE, OPENCODE_LIMITS_SOURCES

    assert OPENCODE_LIMITS_SOURCES == ("off", "usage-api")
    assert DEFAULT_OPENCODE_LIMITS_SOURCE == "off"


def test_write_limits_key_flips_opencode_limits_source_and_refuses_other_values(
    tmp_path: Path,
) -> None:
    from remote_agents.config import write_limits_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")
    write_limits_key(path, "opencode_limits_source", "usage-api")
    on = path.read_text(encoding="utf-8")
    assert 'opencode_limits_source = "usage-api"' in on
    assert load_config(path).opencode_limits_source == "usage-api"
    assert _read_opencode_source(path) == "usage-api"
    assert everything_but(on, "opencode_limits_source") == everything_but(
        before, "opencode_limits_source"
    )
    with pytest.raises(ConfigError, match="limits.opencode_limits_source"):
        write_limits_key(path, "opencode_limits_source", "api")  # type: ignore[arg-type]
    write_limits_key(path, "opencode_limits_source", "off")
    assert _read_opencode_source(path) == "off"


def test_agy_limits_source_is_off_until_it_is_chosen(tmp_path: Path) -> None:
    from remote_agents.adapters.agents.agy.limits_source import USAGE_COMMAND
    from remote_agents.config import (
        AGY_LIMITS_SOURCES,
        DEFAULT_AGY_LIMITS_SOURCE,
        describe_schema_drift,
    )

    path = write_config(tmp_path, example(tmp_path))
    assert load_config(path).agy_limits_source == DEFAULT_AGY_LIMITS_SOURCE == "off"
    assert describe_schema_drift(path)["missing"] == []
    assert AGY_LIMITS_SOURCES == ("off", USAGE_COMMAND)


@pytest.mark.parametrize("value", ["off", "usage-command"])
def test_agy_limits_source_loads_each_legal_value(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, example(tmp_path) + f'agy_limits_source = "{value}"\n')
    assert load_config(path).agy_limits_source == value


@pytest.mark.parametrize("value", ['"on"', '"usage-api"', '"agy"', '""', "1", "true"])
def test_agy_limits_source_refuses_anything_else_by_name(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, example(tmp_path) + f"agy_limits_source = {value}\n")
    with pytest.raises(ConfigError, match="limits.agy_limits_source") as refusal:
        load_config(path)
    assert '"off"' in str(refusal.value) and '"usage-command"' in str(refusal.value)


def test_agy_limits_source_is_rendered_and_written_by_the_one_writer(tmp_path: Path) -> None:
    from remote_agents.config import DEFAULT_LIMITS, render_config, write_limits_key

    paths = {
        "dev_root": tmp_path,
        "registry_path": tmp_path / "registry.yaml",
        "database_path": tmp_path / "sessions.sqlite3",
    }
    assert "agy_limits_source =" not in render_config(**paths), "absent is off"
    chosen = {**DEFAULT_LIMITS, "agy_limits_source": "usage-command"}
    path = write_config(tmp_path, render_config(**paths, limits=chosen))
    assert load_config(path).agy_limits_source == "usage-command"
    with pytest.raises(ConfigError, match="limits.agy_limits_source"):
        render_config(**paths, limits={**DEFAULT_LIMITS, "agy_limits_source": "on"})

    before = path.read_text(encoding="utf-8")
    write_limits_key(path, "agy_limits_source", "off")
    after = path.read_text(encoding="utf-8")
    assert load_config(path).agy_limits_source == "off"
    assert everything_but(after, "agy_limits_source") == everything_but(before, "agy_limits_source")
    with pytest.raises(ConfigError, match="limits.agy_limits_source"):
        write_limits_key(path, "agy_limits_source", "on")
    assert path.read_text(encoding="utf-8") == after


def test_the_selector_literal_for_opencode_limits_source_is_in_the_closed_set() -> None:
    from remote_agents.adapters.agents.opencode.usage import USAGE_API
    from remote_agents.config import DEFAULT_OPENCODE_LIMITS_SOURCE, OPENCODE_LIMITS_SOURCES

    assert USAGE_API in OPENCODE_LIMITS_SOURCES
    assert USAGE_API != DEFAULT_OPENCODE_LIMITS_SOURCE


# --- the switch that says whether a ready handoff is rolled over unattended ------------------


def test_auto_rollover_defaults_to_off_when_absent(tmp_path: Path) -> None:
    """Absent means off: an unattended launch and stop happen only once the owner says so."""
    from remote_agents.config import read_auto_rollover

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).auto_rollover is False
    assert read_auto_rollover(path) is False
    assert read_auto_rollover(tmp_path / "absent.toml") is False


def test_auto_rollover_absent_is_not_drift(tmp_path: Path) -> None:
    """DEC-058: a config written before `[rollover]` existed is not drift, nor is an empty one."""
    from remote_agents.config import describe_schema_drift

    for body in (example(tmp_path), example(tmp_path) + "\n[rollover]\n"):
        drift = describe_schema_drift(write_config(tmp_path, body))
        assert drift["missing"] == [] and drift["unknown"] == [], (body, drift)
        assert load_config(write_config(tmp_path, body)).auto_rollover is False


def test_auto_rollover_loads_a_stated_true(tmp_path: Path) -> None:
    from remote_agents.config import describe_schema_drift, read_auto_rollover

    path = write_config(tmp_path, example(tmp_path) + "\n[rollover]\nauto_rollover = true\n")

    assert load_config(path).auto_rollover is True
    assert read_auto_rollover(path) is True
    drift = describe_schema_drift(path)
    assert drift["unknown"] == [] and drift["missing"] == []


@pytest.mark.parametrize("value", ["1", '"false"', '"true"', "0"])
def test_auto_rollover_refuses_anything_but_a_bool_by_name(tmp_path: Path, value: str) -> None:
    """The loader refuses a non-bool; the fresh reader falls toward off instead."""
    from remote_agents.config import read_auto_rollover

    path = write_config(tmp_path, example(tmp_path) + f"\n[rollover]\nauto_rollover = {value}\n")

    with pytest.raises(ConfigError, match="rollover.auto_rollover"):
        load_config(path)
    assert read_auto_rollover(path) is False


def test_the_rollover_table_refuses_an_unknown_key(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + "\n[rollover]\nauto_rolover = true\n")

    with pytest.raises(ConfigError, match="rollover"):
        load_config(path)


@pytest.mark.parametrize(
    "body",
    [
        "this is not toml [[[",
        '[rollover]\nauto_rollover = "true"\n',
        "[rollover]\nauto_rollover = 1\n",
        "rollover = 1\n",
        "[limits]\nmax_label_length = 40\n",
        "[rollover]\nauto_rollover = false\n",
    ],
)
def test_the_fresh_read_of_auto_rollover_fails_toward_off(tmp_path: Path, body: str) -> None:
    """The pass launches and stops sessions on this answer, so every doubt is off."""
    from remote_agents.config import read_auto_rollover

    assert read_auto_rollover(write_config(tmp_path, body)) is False


def test_auto_rollover_writer_adds_the_table_and_changes_no_other_byte(tmp_path: Path) -> None:
    """The first flip on a host that never had `[rollover]` appends it; later flips edit it."""
    from remote_agents.config import read_auto_rollover, write_config_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_config_key(path, "rollover", "auto_rollover", True)
    on = path.read_text(encoding="utf-8")
    assert on.startswith(before)
    assert "[rollover]\nauto_rollover = true" in on
    assert load_config(path).auto_rollover is True
    assert read_auto_rollover(path) is True

    write_config_key(path, "rollover", "auto_rollover", False)
    off = path.read_text(encoding="utf-8")
    assert off.count("auto_rollover =") == 1 and off.count("[rollover]") == 1
    assert everything_but(off, "auto_rollover") == everything_but(on, "auto_rollover")
    assert load_config(path).auto_rollover is False
    assert read_auto_rollover(path) is False


@pytest.mark.parametrize("value", [1, 0, "false", "true", None])
def test_auto_rollover_writer_refuses_a_non_bool(tmp_path: Path, value: object) -> None:
    from remote_agents.config import write_config_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match="auto_rollover"):
        write_config_key(path, "rollover", "auto_rollover", value)  # type: ignore[arg-type]

    assert path.read_bytes() == before


def test_the_shipped_example_carries_auto_rollover_off() -> None:
    from remote_agents.config import describe_schema_drift

    shipped = Path("config/remote-agents.example.toml").read_text(encoding="utf-8")
    drift = describe_schema_drift(Path("config/remote-agents.example.toml"))

    assert "[rollover]\n" in shipped and "auto_rollover = false" in shipped
    assert drift["unknown"] == [] and drift["missing"] == []


# --- the switch that says whether a restart resumes the sessions it interrupted --------------


def test_resume_interrupted_defaults_to_on_when_absent(tmp_path: Path) -> None:
    """Absent means on: a restart that lost the tmux server resumes its sessions by default."""
    from remote_agents.config import read_resume_interrupted

    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).resume_interrupted is True
    assert read_resume_interrupted(path) is True
    assert read_resume_interrupted(path, when_unsure=False) is True


def test_resume_interrupted_absent_is_not_drift(tmp_path: Path) -> None:
    """DEC-058: a config written before `[restart]` existed is not drift, nor is an empty one."""
    from remote_agents.config import describe_schema_drift

    for body in (example(tmp_path), example(tmp_path) + "\n[restart]\n"):
        drift = describe_schema_drift(write_config(tmp_path, body))
        assert drift["missing"] == [] and drift["unknown"] == [], (body, drift)
        assert load_config(write_config(tmp_path, body)).resume_interrupted is True


def test_resume_interrupted_loads_a_stated_false(tmp_path: Path) -> None:
    from remote_agents.config import describe_schema_drift, read_resume_interrupted

    path = write_config(tmp_path, example(tmp_path) + "\n[restart]\nresume_interrupted = false\n")

    assert load_config(path).resume_interrupted is False
    assert read_resume_interrupted(path) is False
    drift = describe_schema_drift(path)
    assert drift["unknown"] == [] and drift["missing"] == []


@pytest.mark.parametrize("value", ["1", '"false"', '"true"', "0"])
def test_resume_interrupted_refuses_anything_but_a_bool_by_name(tmp_path: Path, value: str) -> None:
    from remote_agents.config import read_resume_interrupted

    path = write_config(
        tmp_path, example(tmp_path) + f"\n[restart]\nresume_interrupted = {value}\n"
    )

    with pytest.raises(ConfigError, match="restart.resume_interrupted"):
        load_config(path)
    assert read_resume_interrupted(path) is True
    assert read_resume_interrupted(path, when_unsure=False) is False


def test_the_restart_table_refuses_an_unknown_key_for_resume_interrupted(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + "\n[restart]\nresume_interruptd = true\n")

    with pytest.raises(ConfigError, match=r"^restart has unknown or missing keys"):
        load_config(path)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("this is not toml [[[", None),
        ("restart = 1\n", None),
        ('[restart]\nresume_interrupted = "false"\n', None),
        ("[restart]\nresume_interrupted = 0\n", None),
        ("[limits]\nmax_label_length = 40\n", True),
        ("[restart]\n", True),
        ("[restart]\nresume_interrupted = false\n", False),
        ("[restart]\nresume_interrupted = true\n", True),
    ],
)
def test_the_fresh_read_of_resume_interrupted_takes_when_unsure_in_doubt(
    tmp_path: Path, body: str, expected: bool | None
) -> None:
    """Two callers, two directions: the rows draw the default, the service resumes on a yes."""
    from remote_agents.config import read_resume_interrupted

    path = write_config(tmp_path, body)
    for when_unsure in (True, False):
        want = when_unsure if expected is None else expected
        assert read_resume_interrupted(path, when_unsure=when_unsure) is want, (body, when_unsure)
    assert read_resume_interrupted(tmp_path / "absent.toml") is True
    assert read_resume_interrupted(tmp_path / "absent.toml", when_unsure=False) is False


def test_resume_interrupted_writer_adds_the_table_and_changes_no_other_byte(
    tmp_path: Path,
) -> None:
    """The first flip appends `[restart]`; a written False reads back False, then True again."""
    from remote_agents.config import read_resume_interrupted, write_config_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_text(encoding="utf-8")

    write_config_key(path, "restart", "resume_interrupted", False)
    off = path.read_text(encoding="utf-8")
    assert off.startswith(before)
    assert "[restart]\nresume_interrupted = false" in off
    assert load_config(path).resume_interrupted is False
    assert read_resume_interrupted(path, when_unsure=False) is False
    assert read_resume_interrupted(path) is False

    write_config_key(path, "restart", "resume_interrupted", True)
    on = path.read_text(encoding="utf-8")
    assert on.count("resume_interrupted =") == 1 and on.count("[restart]") == 1
    assert everything_but(on, "resume_interrupted") == everything_but(off, "resume_interrupted")
    assert load_config(path).resume_interrupted is True


def test_resume_interrupted_writer_keeps_the_rollover_table(tmp_path: Path) -> None:
    """Both optional tables can be appended to one file, and each flip edits only its own."""
    from remote_agents.config import read_auto_rollover, read_resume_interrupted, write_config_key

    path = write_config(tmp_path, limits_source_body(tmp_path))

    write_config_key(path, "rollover", "auto_rollover", True)
    write_config_key(path, "restart", "resume_interrupted", False)
    write_config_key(path, "rollover", "auto_rollover", False)

    text = path.read_text(encoding="utf-8")
    assert text.count("[rollover]") == 1 and text.count("[restart]") == 1
    assert read_auto_rollover(path) is False
    assert read_resume_interrupted(path) is False


@pytest.mark.parametrize("value", [1, 0, "false", "true", None])
def test_resume_interrupted_writer_refuses_a_non_bool(tmp_path: Path, value: object) -> None:
    from remote_agents.config import write_config_key

    path = write_config(tmp_path, limits_source_body(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match=r"restart\.resume_interrupted must be true or false"):
        write_config_key(path, "restart", "resume_interrupted", value)  # type: ignore[arg-type]

    assert path.read_bytes() == before


@pytest.mark.parametrize("value", ["approve_for_me", "ask", "full_access", "provider_default"])
def test_codex_permission_defaults_load_all_closed_values(tmp_path, value):
    path = write_config(
        tmp_path, example(tmp_path) + f'\n[codex]\ndefault_permissions = "{value}"\n'
    )
    load_config(path)
    assert read_permission_default(path, "codex") == value


def test_codex_permission_default_is_approve_for_me_when_absent(tmp_path):
    assert (
        read_permission_default(write_config(tmp_path, example(tmp_path)), "codex")
        == "approve_for_me"
    )


@pytest.mark.parametrize("value", ['"invented"', "true", "123"])
def test_invalid_codex_permission_defaults_are_refused(tmp_path, value):
    path = write_config(tmp_path, example(tmp_path) + f"\n[codex]\ndefault_permissions = {value}\n")
    with pytest.raises(ConfigError, match="codex.default_permissions"):
        load_config(path)


def test_codex_permissions_reject_unknown_keys(tmp_path):
    path = write_config(tmp_path, example(tmp_path) + '\n[codex]\nunknown = "ask"\n')
    with pytest.raises(ConfigError):
        load_config(path)


def test_a_mistake_in_the_permissions_table_is_named_by_its_own_key(tmp_path):
    from remote_agents import config as module

    path = write_config(tmp_path, example(tmp_path) + '\n[permissions]\nclaude = "ask"\n')
    assert module.describe_schema_drift(path)["unknown"] == []
    with pytest.raises(ConfigError, match=r"permissions\.claude"):
        module.write_config_key(path, "permissions", "claude", "anything")
    path.write_text(path.read_text().replace("claude =", "claud ="))
    assert module.describe_schema_drift(path)["unknown"] == ["claud"]


def test_permission_save_preserves_a_concurrent_edit(tmp_path, monkeypatch):
    from remote_agents import config as module

    path = write_config(tmp_path, example(tmp_path) + '\n[codex]\ndefault_permissions = "ask"\n')
    original = module._replace_table_line

    def competing_edit(text, table, key, line):
        path.write_text(
            path.read_text().replace("project_page_size = 10", "project_page_size = 11")
        )
        return original(text, table, key, line)

    monkeypatch.setattr(module, "_replace_table_line", competing_edit)
    with pytest.raises(ConfigError, match="changed since it was read"):
        module.write_config_key(path, "codex", "default_permissions", "full_access")
    assert "project_page_size = 11" in path.read_text()
    assert 'default_permissions = "ask"' in path.read_text()
    assert not list(tmp_path.glob(".config.toml.*.tmp"))


def _save_setting_in_child(path, table, key, value, ready, release, outcome, attempting=None):
    """Pause one independent writer precisely after its stale-byte check."""
    from remote_agents import config as module

    if attempting is not None:
        original_flock = module.fcntl.flock

        def report_lock_attempt(fd, mode):
            attempting.set()
            return original_flock(fd, mode)

        module.fcntl.flock = report_lock_attempt

    if ready is not None:
        original_replace = module.os.replace

        def wait_before_replace(source, target):
            ready.set()
            if not release.wait(5):
                raise RuntimeError("parent did not release writer")
            original_replace(source, target)

        module.os.replace = wait_before_replace
    try:
        module.write_config_key(path, table, key, value)
        outcome.put(None)
    except Exception as error:
        outcome.put(str(error))


@pytest.mark.parametrize(
    "table,key,value",
    [
        ("limits", "resume_after_limit", False),
        ("rollover", "auto_rollover", True),
        ("restart", "resume_interrupted", False),
        ("remote_control", "agy_start_connected", True),
        ("codex", "default_permissions", "ask"),
    ],
)
def test_independent_setting_writers_preserve_both_updates(tmp_path, table, key, value):
    import multiprocessing
    import tomllib

    context = multiprocessing.get_context("fork")
    ready, release, attempting = context.Event(), context.Event(), context.Event()
    first_result, second_result = context.Queue(), context.Queue()
    path = write_config(tmp_path, example(tmp_path))
    first = context.Process(
        target=_save_setting_in_child,
        args=(
            path,
            "limits",
            "project_page_size",
            11,
            ready,
            release,
            first_result,
        ),
    )
    second = context.Process(
        target=_save_setting_in_child,
        args=(
            path,
            table,
            key,
            value,
            None,
            None,
            second_result,
            attempting,
        ),
    )
    first.start()
    try:
        assert ready.wait(5), "first writer never reached the replace boundary"
        second.start()
        assert attempting.wait(5), "second writer never attempted the shared lock"
        # A cooperating writer must wait for the first write to finish, then read its bytes.
        # On the old writer this process finishes here, before the stale first rename.
        second.join(0.3)
        assert second.is_alive(), "second writer bypassed the first writer's lock"
    finally:
        release.set()
        first.join(5)
        if second.pid is not None:
            second.join(5)
        for process in (first, second):
            if process.pid is not None and process.is_alive():
                process.terminate()
                process.join(5)
    assert first.exitcode == second.exitcode == 0
    assert first_result.get(timeout=1) is None
    assert second_result.get(timeout=1) is None
    saved = tomllib.loads(path.read_text())
    assert saved["limits"]["project_page_size"] == 11
    assert saved[table][key] == value


def test_a_waiting_writer_keeps_the_target_it_locked(tmp_path, monkeypatch):
    from remote_agents import config as module

    first = tmp_path / "first.toml"
    other = tmp_path / "other.toml"
    first.write_text(example(tmp_path))
    other.write_text(example(tmp_path))
    alias = tmp_path / "alias.toml"
    alias.symlink_to(first)
    original_flock = module.fcntl.flock

    def retarget_while_waiting(fd, mode):
        alias.unlink()
        alias.symlink_to(other)
        original_flock(fd, mode)

    monkeypatch.setattr(module.fcntl, "flock", retarget_while_waiting)
    module.write_config_key(alias, "codex", "default_permissions", "ask")
    assert 'default_permissions = "ask"' in first.read_text()
    assert other.read_text() == example(tmp_path)


def test_codex_permission_configuration_uses_plain_strings(tmp_path):
    path = write_config(tmp_path, example(tmp_path))
    assert type(read_permission_default(path, "codex")) is str


# --- Sub-plan 5 Task 1.5: `[rollover] mark_at`, the owner's per-profile threshold -------------


def test_mark_at_loads_a_threshold_per_profile(tmp_path: Path) -> None:
    from remote_agents.config import describe_schema_drift

    path = write_config(
        tmp_path, example(tmp_path) + "\n[rollover]\nmark_at = { claude = 80, codex = 85 }\n"
    )

    assert dict(load_config(path).mark_at) == {"claude": 80, "codex": 85}
    drift = describe_schema_drift(path)
    assert drift["unknown"] == [] and drift["missing"] == []


def test_mark_at_absent_marks_nothing(tmp_path: Path) -> None:
    for body in (example(tmp_path), example(tmp_path) + "\n[rollover]\nauto_rollover = true\n"):
        assert dict(load_config(write_config(tmp_path, body)).mark_at) == {}


@pytest.mark.parametrize(
    "value",
    [
        "{ claude = 20 }",
        "{ claude = 100 }",
        "{ claude = 49 }",
        "{ claude = 80.5 }",
        '{ claude = "80" }',
        "{ claude = true }",
        "{ gemini = 80 }",
        "80",
        '"claude=80"',
    ],
    ids=[
        "20",
        "100",
        "49",
        "float",
        "string",
        "bool",
        "unknown-profile",
        "bare-int",
        "string-table",
    ],
)
def test_mark_at_refuses_by_name_and_says_the_range(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, example(tmp_path) + f"\n[rollover]\nmark_at = {value}\n")

    with pytest.raises(ConfigError, match=r"rollover\.mark_at") as raised:
        load_config(path)
    assert "50" in str(raised.value) and "99" in str(raised.value)


def test_the_settings_writer_still_writes_only_the_switch_under_rollover(tmp_path: Path) -> None:
    from remote_agents.config import write_config_key

    path = write_config(tmp_path, example(tmp_path))

    with pytest.raises(ConfigError, match="rollover.mark_at"):
        write_config_key(path, "rollover", "mark_at", True)


def test_mark_at_profiles_are_the_closed_profiles() -> None:
    from remote_agents.config import MARK_AT_PROFILES
    from remote_agents.domain.profiles import closed_profiles

    assert {str(profile.profile_id) for profile in closed_profiles()} == MARK_AT_PROFILES


def test_read_limits_choice_is_the_one_total_reader_of_a_limits_key(tmp_path: Path) -> None:
    """The three named readers are this one function with their key, set and default."""
    from remote_agents.config import read_limits_choice

    path = tmp_path / "config.toml"
    path.write_text('[limits]\nsome_switch = "b"\n', encoding="utf-8")
    assert read_limits_choice(path, "some_switch", ("a", "b"), "a") == "b"
    assert read_limits_choice(path, "some_switch", ("a", "c"), "a") == "a"
    assert read_limits_choice(path, "other_switch", ("a", "b"), "a") == "a"
    assert read_limits_choice(tmp_path / "absent.toml", "some_switch", ("a", "b"), "b") == "b"


# --- [limit_accounts]: a provider account's switch, under its id ---------------------------------


def test_a_file_with_limit_accounts_loads_whatever_accounts_it_names(tmp_path: Path) -> None:
    """A later release may have written an account, or a value, this one does not know."""
    before = load_config(write_config(tmp_path, example(tmp_path)))
    path = write_config(
        tmp_path, example(tmp_path) + '\n[limit_accounts]\nollama-cloud = "on"\nx2 = "later"\n'
    )

    loaded = load_config(path)
    assert before.limit_accounts == {}
    assert loaded.limit_accounts == {"ollama-cloud": "on", "x2": "later"}
    assert replace(loaded, limit_accounts={}) == before
    drift = describe_schema_drift(path)
    assert drift["readable"] is True
    assert drift["unknown"] == drift["missing"] == drift["invalid"] == []


def test_a_file_without_limit_accounts_is_not_drift(tmp_path: Path) -> None:
    drift = describe_schema_drift(write_config(tmp_path, example(tmp_path)))

    assert drift["readable"] is True
    assert drift["missing"] == []


@pytest.mark.parametrize("value", ["true", "1", '["hunter2"]', '{ key = "hunter2" }'])
def test_a_limit_account_that_is_not_text_is_named_and_its_value_is_not(
    tmp_path: Path, value: str
) -> None:
    path = write_config(
        tmp_path, example(tmp_path) + f"\n[limit_accounts]\nollama-cloud = {value}\n"
    )

    with pytest.raises(ConfigError, match=r"limit_accounts\.ollama-cloud") as refusal:
        load_config(path)
    assert "hunter2" not in str(refusal.value)
    drift = describe_schema_drift(path)
    assert drift["readable"] is False
    assert drift["invalid"] == [str(refusal.value)]


@pytest.mark.parametrize("key", ["Ollama-Cloud", "ollama_cloud", '"ollama cloud"', '"é"', '""'])
def test_a_limit_account_key_that_is_not_an_account_id_is_named(tmp_path: Path, key: str) -> None:
    path = write_config(tmp_path, example(tmp_path) + f'\n[limit_accounts]\n{key} = "hunter2"\n')

    with pytest.raises(ConfigError, match="limit_accounts") as refusal:
        load_config(path)
    assert repr(key.strip('"')) in str(refusal.value)
    assert "hunter2" not in str(refusal.value)


def test_limit_accounts_must_be_a_table(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="limit_accounts must be a TOML table"):
        load_config(write_config(tmp_path, 'limit_accounts = "on"\n' + example(tmp_path)))


@pytest.mark.parametrize(
    ("body", "named"),
    [
        ("[limit_accounts]\nollama-cloud = on\n", ", the line of limit_accounts.ollama-cloud"),
        ('[limit_accounts]\nx = "on"\ny-2 = off\n', ", the line of limit_accounts.y-2"),
        ("limit_accounts = { ollama-cloud = on }\n", ", the line of limit_accounts"),
        # An account may have the name of a table or a key of another table.
        ("[limit_accounts]\ncodex = on\n", ", the line of limit_accounts.codex"),
        ("[limit_accounts]\nclaude = on\n", ", the line of limit_accounts.claude"),
        # Outside the table, and for a name no account has, nothing typed is repeated.
        ("[codex]\nollama-cloud = on\n", ""),
        ("[limit_accounts]\nHunter2 = on\n", ""),
    ],
)
def test_an_unquoted_limit_account_is_named_too(tmp_path: Path, body: str, named: str) -> None:
    """`ollama-cloud = on` breaks the file rather than the key, and is the likely slip."""
    path = write_config(tmp_path, body)

    with pytest.raises(ConfigError) as refusal:
        load_config(path)
    said = str(refusal.value)
    assert said.partition(")")[2] == named
    assert describe_schema_drift(path)["detail"] == said


def test_an_accounts_switch_is_read_from_its_own_table(tmp_path: Path) -> None:
    body = example(tmp_path) + '\n[limit_accounts]\nollama-cloud = "on"\nx2 = "later"\n'
    path = write_config(tmp_path, body)

    def read(account: str) -> str:
        return read_limits_choice(path, account, ("off", "on"), "off", table="limit_accounts")

    assert (read("ollama-cloud"), read("x2"), read("absent")) == ("on", "off", "off")
    assert read_limits_choice(path, "ollama-cloud", ("off", "on"), "off") == "off"


def test_the_one_writer_adds_the_accounts_table_and_then_its_lines(tmp_path: Path) -> None:
    body = example(tmp_path)
    path = write_config(tmp_path, body)

    write_config_key(path, "limit_accounts", "ollama-cloud", "on")
    write_config_key(path, "limit_accounts", "x2", "on")
    write_config_key(path, "limit_accounts", "ollama-cloud", "off")

    assert path.read_text() == body + '\n[limit_accounts]\nollama-cloud = "off"\nx2 = "on"\n'
    assert load_config(path).limit_accounts == {"ollama-cloud": "off", "x2": "on"}


@pytest.mark.parametrize(
    ("account", "value"),
    [("Ollama", "on"), ("ollama cloud", "on"), ("", "on"), ("ollama-cloud", True)],
)
def test_the_writer_refuses_what_the_loader_would(
    tmp_path: Path, account: str, value: object
) -> None:
    path = write_config(tmp_path, example(tmp_path))
    before = path.read_text()

    with pytest.raises(ConfigError, match="limit_accounts"):
        write_config_key(path, "limit_accounts", account, value)
    assert path.read_text() == before


def test_a_settings_press_keeps_the_limit_accounts_table(tmp_path: Path) -> None:
    body = example(tmp_path) + '\n[limit_accounts]\nollama-cloud = "on"\n'
    path = write_config(tmp_path, body)

    write_limits_key(path, "claude_limits_source", "usage-api")

    assert path.read_text().endswith('\n[limit_accounts]\nollama-cloud = "on"\n')
    assert load_config(path).claude_limits_source == "usage-api"


# --- `opencode_limits_source = "ollama-cloud"`: a value until 0.98.0, an account since ----------

_LEGACY = 'opencode_limits_source = "ollama-cloud"\n'


def _switches(path: Path) -> tuple[str, str]:
    """Ollama Cloud's switch and OpenCode's, as their readers and their Settings rows see them."""
    account = read_limits_choice(path, "ollama-cloud", ("off", "on"), "off", table="limit_accounts")
    loaded = load_config(path)
    assert loaded.limit_accounts.get("ollama-cloud", "off") == account
    assert loaded.opencode_limits_source == _read_opencode_source(path)
    return account, _read_opencode_source(path)


def test_the_moved_value_reads_as_the_account_on_and_opencode_off(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + _LEGACY)
    before = path.read_bytes()

    assert _switches(path) == ("on", "off")
    assert path.read_bytes() == before
    assert describe_schema_drift(path)["readable"] is True


@pytest.mark.parametrize("stated", ["on", "off"])
def test_what_the_accounts_table_states_wins_over_the_moved_value(
    tmp_path: Path, stated: str
) -> None:
    """The file a stop between a press's two writes leaves."""
    table = f'\n[limit_accounts]\nollama-cloud = "{stated}"\n'
    path = write_config(tmp_path, example(tmp_path) + _LEGACY + table)

    assert _switches(path) == (stated, "off")


def test_the_moved_value_turns_on_no_other_account(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + _LEGACY + '\n[limit_accounts]\nx2 = "on"\n')

    assert load_config(path).limit_accounts == {"x2": "on", "ollama-cloud": "on"}
    assert read_limits_choice(path, "x3", ("off", "on"), "off", table="limit_accounts") == "off"


_ACCOUNT_PRESS = ("limit_accounts", "ollama-cloud", "off")
_OPENCODE_PRESS = ("limits", "opencode_limits_source", "usage-api")


@pytest.mark.parametrize(
    ("press", "account", "after"),
    [(_ACCOUNT_PRESS, "off", ("off", "off")), (_OPENCODE_PRESS, "on", ("on", "usage-api"))],
)
def test_a_press_on_either_row_writes_the_account_first_and_then_opencodes_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, press, account: str, after
) -> None:
    """Red in the other order: a stop between the two would leave the account off unasked."""
    from remote_agents import config

    path = write_config(tmp_path, example(tmp_path) + _LEGACY)
    writes: list[tuple] = []
    real = config._write_config_key_locked

    def recording(target, *written):
        writes.append(written)
        real(target, *written)

    monkeypatch.setattr(config, "_write_config_key_locked", recording)

    write_config_key(path, *press)

    opencode = press[2] if press == _OPENCODE_PRESS else "off"
    assert writes == [
        ("limit_accounts", "ollama-cloud", account),
        ("limits", "opencode_limits_source", opencode),
    ]
    assert _switches(path) == after
    assert "ollama-cloud" not in path.read_text().partition("[limit_accounts]")[0]

    writes.clear()
    write_config_key(path, *press)
    assert writes == [press], "the value has moved; the next press is one write"


@pytest.mark.parametrize(
    ("press", "between"), [(_ACCOUNT_PRESS, ("off", "off")), (_OPENCODE_PRESS, ("on", "off"))]
)
def test_a_stop_between_the_two_writes_leaves_no_reading_nobody_chose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, press, between
) -> None:
    from remote_agents import config

    path = write_config(tmp_path, example(tmp_path) + _LEGACY)
    real = config._write_config_key_locked
    done: list[tuple] = []

    def stopping(target, *written):
        if done:
            raise KeyboardInterrupt
        done.append(written)
        real(target, *written)

    with monkeypatch.context() as patch:
        patch.setattr(config, "_write_config_key_locked", stopping)
        with pytest.raises(KeyboardInterrupt):
            write_config_key(path, *press)

    assert _LEGACY in path.read_text()
    assert _switches(path) == between

    write_config_key(path, *press)
    assert _LEGACY not in path.read_text()


def test_a_press_on_another_switch_leaves_the_moved_value_where_it_is(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + _LEGACY)

    write_limits_key(path, "claude_limits_source", "usage-api")

    assert _LEGACY in path.read_text() and "[limit_accounts]" not in path.read_text()
    assert _switches(path) == ("on", "off")


def test_nothing_writes_the_moved_value_back(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match="opencode_limits_source"):
        write_limits_key(path, "opencode_limits_source", "ollama-cloud")
    assert path.read_bytes() == before


def test_the_shipped_example_config_lists_every_provider_account_and_turns_none_on() -> None:
    from remote_agents.adapters.accounts.registry import account_descriptors

    shipped = tomllib.loads(Path("config/remote-agents.example.toml").read_text(encoding="utf-8"))

    assert shipped["limit_accounts"] == {str(each.id): "off" for each in account_descriptors()}


@pytest.mark.parametrize("spelled", ['"{}"', "'{}'"])
@pytest.mark.parametrize(
    ("table", "key", "before", "after"),
    [
        ("limit_accounts", "ollama-cloud", "on", "off"),
        ("limits", "claude_limits_source", "status-line", "usage-api"),
    ],
)
def test_a_key_in_quotes_is_rewritten_in_place(
    tmp_path: Path, spelled: str, table: str, key: str, before: str, after: str
) -> None:
    """The owner's spelling of the key, its spacing and the comment behind it all stay."""
    from remote_agents.config import write_config_key

    named = spelled.format(key)
    path = tmp_path / "config.toml"
    path.write_text(f'[{table}]\n  {named}  = "{before}"  # mine\nother = 1\n', encoding="utf-8")

    write_config_key(path, table, key, after)

    assert path.read_text(encoding="utf-8") == (
        f'[{table}]\n  {named}  = "{after}"  # mine\nother = 1\n'
    )


@pytest.mark.parametrize(
    "stated", ['limit_accounts = { ollama-cloud = "on" }\n', 'limit_accounts.ollama-cloud = "on"\n']
)
def test_a_table_the_writer_cannot_edit_is_refused_by_the_form_it_needs(
    tmp_path: Path, stated: str
) -> None:
    from remote_agents.config import write_config_key

    path = tmp_path / "config.toml"
    path.write_text(stated, encoding="utf-8")

    with pytest.raises(
        ConfigError, match=r"needs a \[limit_accounts\] line .*one key on each line"
    ):
        write_config_key(path, "limit_accounts", "ollama-cloud", "off")
    assert path.read_text(encoding="utf-8") == stated


# --- `[models]` and `[efforts]`: the stored model and effort defaults per profile ------------


def _model_tables_body(
    tmp_path: Path,
    *,
    models: dict[str, str] | None = None,
    efforts: dict[str, str] | None = None,
) -> str:
    import json

    body = example(tmp_path)
    for table, values in (("models", models or {}), ("efforts", efforts or {})):
        if not values:
            continue
        body += f"\n[{table}]\n" + "".join(
            f"{key} = {json.dumps(value)}\n" for key, value in values.items()
        )
    return body


def test_model_default_tables_load_per_profile_and_absent_tables_change_nothing(
    tmp_path: Path,
) -> None:
    from remote_agents.config import describe_schema_drift, read_model_default

    plain = write_config(tmp_path, example(tmp_path))
    config = load_config(plain)
    assert dict(config.models) == {} and dict(config.efforts) == {}
    assert (
        describe_schema_drift(plain)["unknown"] == []
        and describe_schema_drift(plain)["missing"] == []
    )
    assert read_model_default(plain, "claude") == (None, None)

    body = _model_tables_body(
        tmp_path,
        models={"claude": "claude-opus-4", "codex": "own"},
        efforts={"claude": "high", "codex": "own"},
    )
    path = write_config(tmp_path, body)
    config = load_config(path)
    assert dict(config.models) == {"claude": "claude-opus-4", "codex": "own"}
    assert dict(config.efforts) == {"claude": "high", "codex": "own"}
    assert read_model_default(path, "claude") == ("claude-opus-4", "high")
    assert read_model_default(path, "codex") == ("own", "own")
    assert read_model_default(path, "pi") == (None, None)
    drift = describe_schema_drift(path)
    assert drift["unknown"] == [] and drift["missing"] == []


@pytest.mark.parametrize(
    "value",
    ["-leading", "--model", "has space", 'has"quote', "has'single", "has\nnewline", "x" * 101, ""],
)
def test_models_table_refuses_a_value_outside_the_rule_by_key(tmp_path: Path, value: str) -> None:
    import json

    path = write_config(
        tmp_path, _model_tables_body(tmp_path) + f"\n[models]\nclaude = {json.dumps(value)}\n"
    )

    with pytest.raises(ConfigError, match=r"models\.claude") as refused:
        load_config(path)
    assert "100" in str(refused.value)


@pytest.mark.parametrize(
    ("profile", "value"),
    [
        ("claude", "bogus"),
        ("pi", "bogus"),
        ("agy", "bogus"),
        ("codex", "high"),
        ("opencode", "high"),
    ],
)
def test_efforts_table_refuses_a_level_the_agent_does_not_declare_by_key(
    tmp_path: Path, profile: str, value: str
) -> None:
    path = write_config(tmp_path, _model_tables_body(tmp_path, efforts={profile: value}))

    with pytest.raises(ConfigError, match=rf"efforts\.{profile}"):
        load_config(path)


@pytest.mark.parametrize("table", ["models", "efforts"])
def test_model_default_tables_refuse_a_key_for_an_unknown_profile(
    tmp_path: Path, table: str
) -> None:
    path = write_config(
        tmp_path, _model_tables_body(tmp_path) + f'\n[{table}]\nunknown-agent = "own"\n'
    )

    with pytest.raises(ConfigError, match=rf"{table}\.unknown-agent"):
        load_config(path)


@pytest.mark.parametrize("value", ["1", "true"])
def test_an_effort_table_value_must_be_text_and_is_refused_by_key(
    tmp_path: Path, value: str
) -> None:
    path = write_config(tmp_path, _model_tables_body(tmp_path) + f"\n[efforts]\nclaude = {value}\n")

    with pytest.raises(ConfigError, match=r"efforts\.claude"):
        load_config(path)


def test_model_defaults_writer_uses_the_one_writer_and_keeps_every_other_byte(
    tmp_path: Path,
) -> None:
    body = _model_tables_body(
        tmp_path,
        models={"claude": "own"},
        efforts={"claude": "low"},
    )
    original = body + "\n[rollover]\nauto_rollover = false\n"
    path = write_config(tmp_path, original)

    write_config_key(path, "models", "claude", "claude-opus-4")
    edited = path.read_text(encoding="utf-8")
    before_lines = original.splitlines()
    after_lines = edited.splitlines()
    assert len(before_lines) == len(after_lines)
    changed = [
        (before, after)
        for before, after in zip(before_lines, after_lines, strict=True)
        if before != after
    ]
    assert changed == [('claude = "own"', 'claude = "claude-opus-4"')]
    assert load_config(path).models == {"claude": "claude-opus-4"}
    assert load_config(path).efforts == {"claude": "low"}

    write_config_key(path, "efforts", "claude", "high")
    edited = path.read_text(encoding="utf-8")
    assert load_config(path).models == {"claude": "claude-opus-4"}
    assert load_config(path).efforts == {"claude": "high"}
    assert "\n[rollover]\nauto_rollover = false\n" in edited


def test_model_default_writer_adds_the_table_and_changes_no_other_table(tmp_path: Path) -> None:
    body = example(tmp_path)
    path = write_config(tmp_path, body)

    write_config_key(path, "models", "claude", "claude-opus-4")
    write_config_key(path, "efforts", "claude", "high")

    text = path.read_text(encoding="utf-8")
    assert text.startswith(body)
    assert text.endswith('[models]\nclaude = "claude-opus-4"\n\n[efforts]\nclaude = "high"\n')
    assert load_config(path).models == {"claude": "claude-opus-4"}
    assert load_config(path).efforts == {"claude": "high"}


@pytest.mark.parametrize(
    ("table", "key", "value"),
    [
        ("models", "unknown-agent", "own"),
        ("models", "claude", "has space"),
        ("models", "claude", "-leading"),
        ("efforts", "unknown-agent", "own"),
        ("efforts", "claude", "bogus"),
        ("efforts", "codex", "high"),
    ],
)
def test_model_default_writer_refuses_what_the_loader_would(
    tmp_path: Path, table: str, key: str, value: object
) -> None:
    path = write_config(tmp_path, example(tmp_path))
    before = path.read_bytes()

    with pytest.raises(ConfigError, match=rf"{table}\.{key}"):
        write_config_key(path, table, key, value)  # type: ignore[arg-type]

    assert path.read_bytes() == before


def test_reading_one_model_default_ignores_a_bad_value_for_another_profile(
    tmp_path: Path,
) -> None:
    from remote_agents.config import read_model_default

    path = write_config(
        tmp_path,
        _model_tables_body(tmp_path, models={"claude": "has space", "codex": "codex-model"}),
    )

    assert read_model_default(path, "codex") == ("codex-model", None)
    with pytest.raises(ConfigError, match=r"models\.claude"):
        read_model_default(path, "claude")


def test_the_model_name_rule_is_the_same_in_config_and_domain() -> None:
    from remote_agents.config import _MODEL_NAME
    from remote_agents.domain.model_defaults import (
        MODEL_NAME_RULE,
        ModelDefaultError,
        validate_model_name,
    )

    assert _MODEL_NAME.pattern == r"[A-Za-z0-9._:/-]{1,100}"
    for value in ("-leading", "has space", 'quote"', "line\nbreak", "x" * 101, ""):
        with pytest.raises(ModelDefaultError) as raised:
            validate_model_name(value)
        assert str(raised.value) == MODEL_NAME_RULE


def test_model_default_profiles_and_levels_match_the_vertical_declarations() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.config import (
        MODEL_DEFAULT_EFFORT_LEVELS,
        MODEL_DEFAULT_OWN,
        MODEL_DEFAULT_PROFILES,
    )
    from remote_agents.domain.model_defaults import OWN_DEFAULT

    declared = {
        str(descriptor.profile_id): descriptor.model_defaults
        for descriptor in provider_descriptors()
        if descriptor.model_defaults is not None
    }
    assert MODEL_DEFAULT_PROFILES == set(declared)
    assert dict(MODEL_DEFAULT_EFFORT_LEVELS) == {
        profile: declaration.effort_levels for profile, declaration in declared.items()
    }
    assert MODEL_DEFAULT_OWN == OWN_DEFAULT == "own"


# --- [telegram.agent_icons]: a custom emoji for an agent ----------------------------------------


def test_agent_icons_load_by_profile_and_their_absence_is_not_drift(tmp_path: Path) -> None:
    plain = write_config(tmp_path, example(tmp_path))
    assert load_config(plain).agent_icons == {}
    assert describe_schema_drift(plain)["missing"] == []
    icons = '\n[telegram.agent_icons]\nclaude = "5368324170671202286"\n'
    assert load_config(write_config(tmp_path, example(tmp_path) + icons)).agent_icons == {
        "claude": "5368324170671202286"
    }


@pytest.mark.parametrize(
    "table",
    [
        '[telegram.agent_icons]\nnobody = "1"\n',
        "[telegram.agent_icons]\nclaude = 5368324170671202286\n",
        '[telegram.agent_icons]\nclaude = "✳️"\n',
        '[telegram]\nagent_icons = "x"\n',
    ],
)
def test_an_agent_icon_that_is_no_emoji_id_is_refused_by_name(tmp_path: Path, table: str) -> None:
    with pytest.raises(ConfigError, match="telegram.agent_icons maps a profile id"):
        load_config(write_config(tmp_path, example(tmp_path) + "\n" + table))


def test_an_unknown_telegram_key_is_refused(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + "\n[telegram]\nicons = 1\n")
    with pytest.raises(ConfigError, match="telegram has unknown or missing keys"):
        load_config(path)
    assert describe_schema_drift(path)["unknown"] == ["icons"]


def test_the_telemetry_port_is_absent_until_it_is_set(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path))

    assert load_config(path).telemetry_port is None
    assert describe_schema_drift(path)["missing"] == []

    path = write_config(tmp_path, example(tmp_path) + "\n[telemetry]\n")
    assert load_config(path).telemetry_port is None
    assert describe_schema_drift(path)["missing"] == []


@pytest.mark.parametrize("port", [1024, 4318, 65535])
def test_a_telemetry_port_loads(tmp_path: Path, port: int) -> None:
    path = write_config(tmp_path, example(tmp_path) + f"\n[telemetry]\nport = {port}\n")

    assert load_config(path).telemetry_port == port
    assert describe_schema_drift(path)["unknown"] == []


@pytest.mark.parametrize("port", ["0", "80", "1023", "65536", "-1", "true", '"4318"', "4318.0"])
def test_a_telemetry_port_outside_the_rule_is_refused_by_name(tmp_path: Path, port: str) -> None:
    path = write_config(tmp_path, example(tmp_path) + f"\n[telemetry]\nport = {port}\n")

    with pytest.raises(ConfigError, match=r"telemetry\.port"):
        load_config(path)


def test_an_unknown_telemetry_key_is_refused(tmp_path: Path) -> None:
    path = write_config(tmp_path, example(tmp_path) + '\n[telemetry]\nhost = "0.0.0.0"\n')

    with pytest.raises(ConfigError, match="telemetry"):
        load_config(path)


def test_the_shipped_example_names_the_telemetry_port_and_sets_none() -> None:
    text = Path("config/remote-agents.example.toml").read_text(encoding="utf-8")

    assert "# port = " in text
    assert "telemetry" not in tomllib.loads(text) or "port" not in tomllib.loads(text)["telemetry"]
