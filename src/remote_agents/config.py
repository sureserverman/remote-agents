"""Closed, non-secret configuration for the local control plane."""

from __future__ import annotations

import fcntl
import os
import re
import stat
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import KW_ONLY, dataclass, field
from functools import partial
from pathlib import Path
from types import MappingProxyType


class ConfigError(ValueError):
    """Raised when configuration is unsafe, incomplete, or not in the closed schema."""


_UNREADABLE = (OSError, ValueError, RecursionError)
"""What reading and parsing a file can raise: out of `tomllib`, a number of too many digits is a
plain `ValueError`, and a list too deep a `RecursionError`."""

_LONGEST_NAMED = 4096
"""The longest line whose key is looked for: the search takes the square of the length."""


def _key_on_the_line(path: Path, error: Exception) -> str:
    """Which of this schema's keys holds what is not TOML, or nothing.

    `key = on` breaks the file rather than the key, so no check of the key ever runs. Only a name
    the schema has is repeated: whatever else is there was typed by somebody.
    """
    if isinstance(error, UnicodeDecodeError):
        before = error.object[: error.start].decode("utf-8", "replace")
        above, _, line = before.replace("\r\n", "\n").rpartition("\n")
    else:
        at = re.search(r"\(at (?:line (\d+), column (\d+)|end of document)\)$", str(error))
        if at is None or not isinstance(error, tomllib.TOMLDecodeError):
            return ""
        try:
            lines = path.read_text(encoding="utf-8").split("\n")
        except (OSError, UnicodeDecodeError):
            return ""
        if at.group(1):
            lines = lines[: int(at.group(1))]
            lines[-1] = lines[-1][: int(at.group(2))]
        above, line = "\n".join(lines[:-1]), lines[-1]
    if len(line) > _LONGEST_NAMED:
        return ""
    # What is above does not end where the line starts: the line goes on with a longer value.
    rest = _as_toml(above)
    key = "" if rest is None else _account_stated_by(rest, above, line) or _key_stated_by(line)
    return f", the line of {key}" if key else ""


def _account_stated_by(rest: Mapping[str, object], above: str, line: str) -> str:
    """The `[limit_accounts]` key that a line, cut off at its fault, gives a value to.

    That table's keys are account ids, which this schema does not list, so its place in the file
    and its form say that the name is one.
    """
    name, sign, _ = line.partition("=")
    stated = _as_toml(f"{above}\n{name}= 0") if sign else None
    accounts = stated.get("limit_accounts") if stated else None
    if not isinstance(accounts, dict) or accounts == rest.get("limit_accounts"):
        return ""
    account = next(reversed(accounts))
    return f"limit_accounts.{account}" if _ACCOUNT_KEY.fullmatch(account) else ""


def _as_toml(text: str) -> dict[str, object] | None:
    try:
        return tomllib.loads(text)
    except (ValueError, RecursionError):
        return None


def _key_stated_by(line: str) -> str:
    """The key of the schema that a line, cut off at its fault, gives a value to.

    TOML itself is asked what the start of the line states, so that quotes, escapes, dots and
    comments count as they do there, and a name inside the value is never taken for the key. No
    name of the schema holds one of the two signs, so the first sign decides.
    """
    found = ""
    while sign := re.search("[=:]", line):
        stated: object = _as_toml(f"{line[: sign.start()]}= 0")
        while isinstance(stated, dict) and stated:
            name, stated = next(iter(stated.items()))
            if name not in _KEYS:
                return found
            found = name
            if name not in _TOP_LEVEL_KEYS:
                return found
        value = line[sign.end() :].lstrip()
        if stated != 0 or not value.startswith("{"):
            return found
        # A table on one line: its whole members are passed by, and the next one holds the fault.
        line, start, depth = value[1:], 0, 1
        for sign in _INLINE_SIGN.finditer(line):
            depth += {"{": 1, "[": 1, "}": -1, "]": -1}.get(sign.group(), 0)
            if depth == 0 or (depth == 1 and sign.group() == ","):
                if _as_toml(f"x = {{{line[start : sign.start()]}}}") is None:
                    break
                if depth == 0:
                    return found
                start = sign.end()
        line = line[start:]
    return found


_INLINE_SIGN = re.compile(
    r"""\"{3}(?:\\.|[^\\])*?\"{3}|'{3}.*?'{3}|"(?:\\.|[^"\\])*"|'[^']*'|[][{},]"""
)
"""What parts a table on one line, and the strings, in which none of it does."""


def _unreadable(path: Path, error: Exception) -> str:
    """Say why a configuration could not be read, naming the path only when there is one.

    **A path that does not exist is quite likely not a path.** `--config` and `--bot-token-file`
    sit in the same tool, an operator who puts a bot token in the wrong one gets it read back --
    and this message goes to stdout in `doctor`'s report and to stderr from `serve`, `tui` and
    `add-project`. Found by a parametrised sweep looking for exactly this shape somewhere else;
    the same rule already governs `bootstrap._token_from_file`, and it belongs wherever an
    operator-supplied path reaches a message.

    When the file *does* exist, the path is a real path and naming it is what makes the error
    actionable -- a permission problem or a bad encoding needs to say which file.
    """
    if path.exists():
        return f"cannot read configuration: {error}{_key_on_the_line(path, error)}"
    return "cannot read configuration: no such file (the path is not shown)"


@dataclass(frozen=True, slots=True)
class TelegramSecrets:
    """The three credentials, with the one that is a secret kept out of the default repr.

    `repr=False` on `bot_token` is not decoration. Onboarding constructs this type from a
    prompt, a file and the environment, so it now travels through several error paths that did
    not exist when only `serve` built it -- and one `logging.debug("resolved %r", secrets)`, one
    f-string in an exception, or one uncaught traceback rendering its locals would print the
    token verbatim, defeating every careful message this project writes elsewhere. Closing it on
    the type closes it for every caller at once, rather than asking each future one to remember.
    """

    bot_token: str = field(repr=False)
    owner_user_id: int
    owner_chat_id: int


DEFAULT_CLAUDE_CONTEXT_WINDOW = 1_000_000
"""The ceiling assumed when the owner has not stated one, in tokens.

Owner-declared, never inferred (DEC-061). The transcript records what each turn *used* and never
the window it used it out of, and `message.model` reads `claude-opus-5` even under the 1M-context
variant -- checked against six transcripts on this host -- so the ceiling cannot be derived from
anything the provider writes down. This value is the owner's own statement of their plan,
restated here as the default and spelled out in the shipped example where they can correct it.
"""

CLAUDE_LIMITS_SOURCES = ("status-line", "usage-api")
"""Where a Claude session's rate-limit windows may be read from; a closed set, never free text.

`status-line` is this project's own status-line hop, which costs the owner nothing they have not
already granted. `usage-api` additionally lets the service read the OAuth token out of Claude
Code's credential file and call Anthropic's usage endpoint for the figures, keeping the hop as
its fallback -- a credential read and an outbound call the service otherwise never makes. The
file and the host are named in one module, `adapters.agents.claude.usage_api`, and nowhere else
in the code. That is why it is a switch the owner throws rather than a fallback the
service reaches for on its own (DEC-061, amended): the default keeps the old boundary.
"""

DEFAULT_CLAUDE_LIMITS_SOURCE = "status-line"
"""Opt-in means off until the owner says otherwise, and a file that says nothing said nothing."""

CURSOR_LIMITS_SOURCES = ("off", "usage-api")
"""Whether Cursor's monthly usage is read at all; a closed set, never free text.

Cursor writes no usage down on the host, so there is no source that grants nothing new:
`off` reads nothing. `usage-api` lets the service read the login token out of the Cursor CLI's
own auth file and call Cursor's server for the figures -- a credential read and an outbound
call the service otherwise never makes (DEC-061/087). The file and the host are named in one
module, `adapters.agents.cursor.usage_api`, and nowhere else in the code.
"""

DEFAULT_CURSOR_LIMITS_SOURCE = "off"
"""Opt-in means off until the owner says otherwise, and a file that says nothing said nothing."""

OPENCODE_LIMITS_SOURCES = ("off", "usage-api")
"""Whether OpenCode's own account limits are read at all; a closed set, never free text.

`off` reads nothing. `usage-api` lets the service ask the running OpenCode shared service's
read-only limits route for the OpenCode Go allowance and Console budgets. The route lives in
`adapters.agents.opencode.usage` and `usage` never starts the service or reads its provider
login; it uses the service's own existing login and local password. It is an outbound
credential-mediated read, and opt-in (DEC-061/087/110).
"""

DEFAULT_OPENCODE_LIMITS_SOURCE = "off"
"""Opt-in means off until the owner says otherwise, and a file that says nothing said nothing."""

_MOVED_TO_ACCOUNT = ("opencode_limits_source", "ollama-cloud")
"""The `[limits]` key and value that became an account in 0.98.0, under the same id (DEC-200).

A file that states it loads: until `[limit_accounts]` states the account it reads as on, and the
key itself reads as off. Nothing rewrites it but a press on either row (`_writes_of`).
"""

AGY_LIMITS_SOURCES = ("off", "usage-command")
"""Whether Antigravity's account limits are read at all; a closed set, never free text.

`off` asks nothing. `usage-command` lets the service run Antigravity's own usage command, which
calls Google with the owner's login: an outbound call the service otherwise never makes, and so
opt-in (DEC-061). The command is in `adapters.agents.agy.usage`.
"""

DEFAULT_AGY_LIMITS_SOURCE = "off"
"""Opt-in means off until the owner says otherwise, and a file that says nothing said nothing."""

EARLY_RESET_NOTICES = ("off", "1h", "6h")
"""Whether an early limits reset is told, and how long its message stays; a closed set.

`off` sends nothing. `1h` and `6h` send the message and delete it that long after it was sent:
the figures stay on the limits screen, so the message is news and not a record.
"""

DEFAULT_EARLY_RESET_NOTICE = "1h"
"""Told by default, as it was before the owner could choose, and gone an hour later."""

DEFAULT_RESUME_AFTER_LIMIT = True
"""On unless the owner switches it off: they asked for the resume nudge after a lift by default."""

DEFAULT_AUTO_ROLLOVER = False
"""Off until the owner switches it on: a rollover launches and stops sessions alone (DEC-115)."""

DEFAULT_RESUME_INTERRUPTED = True
"""On unless the owner switches it off: a restart that lost the tmux server resumes its sessions."""

DEFAULT_START_CONNECTED = False
"""Off until the owner says so: it opens every later session to the outside."""

DEFAULT_WORKTREE_COPY: tuple[str, ...] = (
    "CLAUDE.md",
    "AGENTS.md",
    ".claude/settings.local.json",
    ".claude/vault-context.md",
)
"""What a fresh session worktree gets copied from the main checkout, when present and untracked.

A worktree holds only tracked files, and projects commonly ignore their agent instructions and
the agent's local permission allowlist (this repository ignores `.claude/` and `CLAUDE.md`), so
an agent started in a bare worktree would work without either.
"""


@dataclass(frozen=True, slots=True)
class AppConfig:
    dev_root: Path
    registry_path: Path
    database_path: Path
    max_label_length: int
    project_page_size: int
    activity_poll_seconds: int

    _: KW_ONLY
    """Everything past here is optional, and named so an insertion cannot shift a caller.

    The same guard `AgentLimits` carries, added for the same reason and immediately earning it:
    adding `claude_context_window_stated` *before* its sibling silently shifted `load_config`'s
    positional call and turned five tests red. Keyword-only makes that a `TypeError` at the call
    site instead of a wrong value at the field.
    """

    claude_context_window: int = DEFAULT_CLAUDE_CONTEXT_WINDOW
    """Defaulted on the type as well as in the schema, because it is optional in both.

    Every other field here is required and stays that way: a caller that forgets one has a bug,
    and the exact-key schema exists to say so. This one is the config's single declaration
    rather than a knob, so a `AppConfig` built without it is a host that has stated nothing --
    exactly what `load_config` produces from a file that states nothing, and the same figure.
    """

    claude_context_window_stated: bool = False
    """Whether the owner actually wrote the ceiling down, as opposed to inheriting the default.

    Carried because presentation has to tell the two apart. A figure the owner stated is their
    assertion and is labelled as one; the default is *this project's* number, and labelling it
    "declared" would credit the owner with a statement they never made -- which is the same
    misattribution DEC-061 forbids in the other direction when a reader invents a figure.
    """

    claude_limits_source: str = DEFAULT_CLAUDE_LIMITS_SOURCE
    """Which of `CLAUDE_LIMITS_SOURCES` the owner chose, or the default when they chose nothing.

    Optional for the ceiling's second reason and not its first: it is a *permission* rather than
    a declaration, and a host that never granted one has plainly not granted it. Requiring the
    key would refuse every config deployed before it existed (DEC-058 says that is not drift),
    and defaulting it to anything but the hop would grant a credential read nobody asked for.
    No `_stated` twin, because nothing presents the default differently from a stated one: the
    hop is the hop whether the owner wrote it down or not.

    **Written by the Settings row on either surface**, through `write_limits_key` and nothing
    else (DEC-088). Sub-plan 01 built the key and its writer with no caller and scrubbed this
    sentence rather than let the docstring promise a control that did not exist yet; sub-plan
    02 built the row, so it goes back. The terminal draws it as
    `settings:claude-limits-source`, the bot as a button of its Usage limits page, and both
    read it back from this file afterwards rather than drawing what they asked for -- two
    surfaces are two writers (DEC-005), so the file is the only thing that knows.
    """

    cursor_limits_source: str = DEFAULT_CURSOR_LIMITS_SOURCE
    """Which of `CURSOR_LIMITS_SOURCES` the owner chose, or off when they chose nothing.

    A permission, optional for `claude_limits_source`'s reason: a host that never granted it
    has not granted it. Written by the Settings row on either surface through
    `write_limits_key`. The Grok limits router reads it afresh through
    `read_limits_choice` on every account read rather than off this field, so a flip
    lands without a restart.
    """

    opencode_limits_source: str = DEFAULT_OPENCODE_LIMITS_SOURCE
    """Which of `OPENCODE_LIMITS_SOURCES` the owner chose, or off when they chose nothing.

    A permission, optional for `claude_limits_source`'s reason. Written by the Settings row on
    either surface through `write_limits_key`. The OpenCode limits router reads it afresh
    through `read_limits_choice` on every account read rather than off this field, so a
    flip lands without a restart.
    """

    agy_limits_source: str = DEFAULT_AGY_LIMITS_SOURCE
    """Which of `AGY_LIMITS_SOURCES` the owner chose, or off when they chose nothing.

    A permission, optional for `claude_limits_source`'s reason. Written by the Settings row on
    either surface, and read afresh through `read_limits_choice` on every account read.
    """

    early_reset_notice: str = DEFAULT_EARLY_RESET_NOTICE
    """Which of `EARLY_RESET_NOTICES` the owner chose, or an hour when they chose nothing.

    Optional, in `[limits]`. Written by the Settings row on either surface through
    `write_limits_key`. The limits watch reads it afresh through `read_early_reset_notice` on
    every pass rather than off this field, so a flip lands without a restart.
    """

    resume_after_limit: bool = DEFAULT_RESUME_AFTER_LIMIT
    """Whether the service types one resume nudge into a limit-stopped session after its lift.

    Optional and **on** when absent: the owner asked for the nudge by default, and a switch is
    how they decline it. Written by the Settings row on either surface through
    `write_limits_key`, the second key DEC-088's one writer carries. The service reads it
    afresh through `read_resume_after_limit` on every lift rather than off this field, so a
    flip lands without a restart.
    """

    auto_rollover: bool = DEFAULT_AUTO_ROLLOVER
    """Whether the service rolls a session over to a fresh one when its workflow hands off.

    Optional and **off** when absent, in its own `[rollover]` table: a rollover launches a
    successor and stops the predecessor unattended, so it waits for the owner to say yes
    (DEC-115). Written by the Settings row on either surface through `write_config_key`. The
    rollover pass reads it afresh through `read_auto_rollover` on every run rather than off
    this field, so a flip lands without a restart.
    """

    resume_interrupted: bool = DEFAULT_RESUME_INTERRUPTED
    """Whether `serve` resumes, at startup, the sessions a lost tmux server interrupted.

    Optional and **on** when absent, in its own `[restart]` table. Written by the Settings row
    on either surface through `write_config_key`. The startup pass reads it afresh through
    `read_resume_interrupted` with `when_unsure=False`, so a half-edited file resumes nothing.
    """

    agy_start_connected: bool = DEFAULT_START_CONNECTED
    """Whether a new or resumed Antigravity session starts with its Remote Control on.

    Optional and **off** when absent, in its own `[remote_control]` table. Written by the Settings
    row on either surface through `write_config_key`. A launch reads it afresh through
    `read_start_connected`, so a flip lands without a restart.
    """

    worktree_copy: tuple[str, ...] = DEFAULT_WORKTREE_COPY
    """`[worktrees] copy`: the repo-relative files a new session worktree copies (BL-116)."""

    limit_accounts: Mapping[str, str] = field(default_factory=dict)
    """`[limit_accounts]`: a provider account's id mapped to its switch as the file states it.

    An id or a value this version does not know stands as written, so that a rollback loads the
    file; the reader of a switch takes such a value for the account's default (DEC-200). Written
    by the account's Settings row, and read afresh on every account read."""

    mark_at: Mapping[str, int] = field(default_factory=dict)
    """`[rollover] mark_at`: a profile id mapped to the context percentage, 50 to 99, at or over
    which a running session of that profile is marked `context N% - roll over?` (BL-119). Only
    a mark: nothing is typed and nothing is pushed (OD-2). Absent marks nothing."""

    worktree_copy_by_project: Mapping[Path, tuple[str, ...]] = field(default_factory=dict)
    """`[worktrees.projects]`: an absolute project path mapped to the list replacing
    `worktree_copy` for that project only."""

    models: Mapping[str, str] = field(default_factory=dict)
    """`[models]`: each profile id mapped to its stored default model, `own` or a valid name."""

    efforts: Mapping[str, str] = field(default_factory=dict)
    """`[efforts]`: each profile id mapped to its stored default effort, `own` or a level."""

    agent_icons: Mapping[str, str] = field(default_factory=dict)
    """`[telegram.agent_icons]`: a profile id mapped to the custom emoji the bot draws for it.
    One left out is drawn with the agent's own glyph."""

    telemetry_port: int | None = None
    """`[telemetry] port`: where the service hears, on this computer only, what the agents it
    launched export about themselves. None, the default, listens nowhere. Read at the start."""

    path: Path | None = None
    """The file this configuration was loaded from, or `None` for one built in memory.

    Carried so a composition can consult the *same* file again later without guessing which
    one that was: `serve` and `tui` take `--config`, so the loaded file is not always
    `ProductionPaths.config_path`. The limits selector reads `claude_limits_source` off this
    path on every account read, which is what lets a Settings flip land without a restart.
    """

    def worktree_copy_for(self, project_path: Path) -> tuple[str, ...]:
        """The copy list for a project: its own `[worktrees.projects]` entry, else the default.

        Matched on the path as written, then on both sides resolved, so a project registered
        through a symlink still finds the entry its owner wrote."""
        own = self.worktree_copy_by_project.get(project_path)
        if own is None:
            resolved = project_path.resolve()
            own = next(
                (
                    entries
                    for key, entries in self.worktree_copy_by_project.items()
                    if key.resolve() == resolved
                ),
                None,
            )
        return self.worktree_copy if own is None else own


_OPTIONAL_TOP_LEVEL_KEYS = frozenset(
    {
        "rollover",
        "restart",
        "worktrees",
        "codex",
        "permissions",
        "remote_control",
        "limit_accounts",
        "models",
        "efforts",
        "telegram",
        "telemetry",
    }
)
_TOP_LEVEL_KEYS = {"paths", "limits", *_OPTIONAL_TOP_LEVEL_KEYS}
_CODEX_KEYS = {"default_permissions"}
_OPTIONAL_CODEX_KEYS = frozenset(_CODEX_KEYS)
PERMISSION_PRESETS = ("approve_for_me", "ask", "full_access", "provider_default")
"""Tables the schema accepts but does not require: a host written before one existed lacks it.

DEC-058 for a whole table rather than a key. `[rollover]` holds only optional keys, so a file
without it states nothing, and that is the default.
"""
_PATH_KEYS = {"dev_root", "registry_path", "database_path"}
_LIMIT_KEYS = {
    "max_label_length",
    "project_page_size",
    "activity_poll_seconds",
    "claude_context_window",
    "claude_limits_source",
    "cursor_limits_source",
    "opencode_limits_source",
    "agy_limits_source",
    "early_reset_notice",
    "resume_after_limit",
}

_RETIRED_LIMIT_KEYS = frozenset({"activity_quiet_polls"})
"""Keys this schema used to require and must still accept, reading nothing from them.

**Without this, retiring a key breaks every host it was written for.** `_require_exact_keys`
refuses unknown *and* missing keys, so simply deleting `activity_quiet_polls` from the set above
makes every config already deployed fail with `limits has unknown or missing keys` -- from
`serve`, `tui` and `add-project` alike, because all three load through here. There is no way to
work around it on the host either: the fix would be to edit a file the operator has no reason to
think is wrong, after an upgrade that gave them no warning.

So a key leaves the schema by moving here rather than by disappearing -- the shape
`claude.hooks.RETIRED_EVENTS` already uses for an event that stops being installed, and what
DEC-051 decided for a signal that stops being produced. Tolerated when present, never required
when absent, never read either way, and never generated into a new file. An entry stays until
every host has rewritten its config; there is no way for this process to know when that is, and
the cost of keeping one is a set union per load.

`activity_quiet_polls` was retired on 2026-08-30 with the `quiet` activity kind. It paced the
pane-digest watch, counting how many identical captures meant an agent had stopped. Nothing
counts captures now. `activity_poll_seconds` is untouched and still paces the title watch and
the spool drain.
"""

_OPTIONAL_LIMIT_KEYS = frozenset(
    {
        "claude_context_window",
        "claude_limits_source",
        "cursor_limits_source",
        "opencode_limits_source",
        "agy_limits_source",
        "early_reset_notice",
        "resume_after_limit",
    }
)
"""Keys the schema accepts but does not require, and the only ones in it.

Every other key here is required on purpose: `_require_exact_keys` refuses a missing one so an
operator's file cannot silently disagree with the service it configures, which is the whole
point of an exact schema and the reason `activity_poll_seconds`' own absence test exists.

These two are different in kind rather than in importance. The ceiling is a **declaration**,
not a knob: Claude publishes no context ceiling anywhere a third party can read, so a percentage
can only be rendered from a number the owner states. A host that has never stated one has an
honest default; a host that has never stated a poll interval has a bug. The source is a
**permission**, and a host that never granted one has not granted it. Requiring either would
also refuse every config already deployed, which is a schema change breaking the hosts it was
written for -- and DEC-058 says a config lacking a new key is not drift.
"""

_ROLLOVER_KEYS = {"auto_rollover", "mark_at"}
_OPTIONAL_ROLLOVER_KEYS = frozenset({"auto_rollover", "mark_at"})
"""Every `[rollover]` key is optional: the switch is off until the owner writes it (DEC-058)."""

_WRITTEN_ROLLOVER_KEYS = frozenset({"auto_rollover"})
"""The `[rollover]` keys a Settings row writes: the switch. `mark_at` is the owner's to type."""

MARK_AT_PROFILES = frozenset({"claude", "codex", "opencode", "cursor-agent", "pi", "agy"})
"""The profile ids `[rollover] mark_at` may name. Spelled here because this root-layer module
may not import the domain; pinned equal to `domain.profiles.closed_profiles()` by
`test_mark_at_profiles_are_the_closed_profiles`."""

MODEL_DEFAULT_PROFILES = frozenset({"claude", "codex", "opencode", "cursor-agent", "pi", "agy"})
"""The profile ids `[models]` and `[efforts]` may name.

Spelled here for the reason `MARK_AT_PROFILES` is: this root-layer module may not import the
domain or the registry. Pinned equal to the profiles whose descriptors declare a model default
by `test_model_default_profiles_and_levels_match_the_vertical_declarations`.
"""

MODEL_DEFAULT_OWN = "own"
"""The stored word meaning "the agent's own configuration": it adds nothing to a launch."""

MODEL_DEFAULT_EFFORT_LEVELS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "claude": ("low", "medium", "high", "xhigh", "max"),
        "codex": (),
        "opencode": (),
        "cursor-agent": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
        "pi": ("off", "minimal", "low", "medium", "high", "xhigh", "max"),
        "agy": ("none", "low", "medium", "high", "xhigh", "max"),
    }
)
"""The effort levels each profile declares; an empty tuple means none is curated.

Restated from the vertical declarations because this layer may not import them, and pinned
equal to each `ProviderDescriptor.model_defaults.effort_levels` by the same test.
"""

_MODEL_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,100}")

_PERMISSION_KEYS = MARK_AT_PROFILES - _TOP_LEVEL_KEYS
"""The `[permissions]` keys: every agent without a table of its own (`permission_key`)."""

MARK_AT_BOUNDS = (50, 99)
"""A mark below half a window is noise, and one at 100 is too late to act on (BL-119)."""

_RESTART_KEYS = {"resume_interrupted"}
_OPTIONAL_RESTART_KEYS = frozenset({"resume_interrupted"})
"""Every `[restart]` key is optional: a file without the table resumes by default (DEC-058)."""

_REMOTE_CONTROL_KEYS = {"agy_start_connected"}
_OPTIONAL_REMOTE_CONTROL_KEYS = frozenset(_REMOTE_CONTROL_KEYS)
"""Every `[remote_control]` key is optional: a file without the table connects no session."""

_WORKTREE_KEYS = {"copy", "projects"}

_TELEGRAM_KEYS = {"agent_icons"}
_OPTIONAL_TELEGRAM_KEYS = frozenset(_TELEGRAM_KEYS)
"""Every `[telegram]` key is optional: a bot without icons draws each agent's own glyph."""

_TELEMETRY_KEYS = {"port"}
_OPTIONAL_TELEMETRY_KEYS = frozenset(_TELEMETRY_KEYS)
"""Every `[telemetry]` key is optional: without a port the service listens nowhere."""

_TELEMETRY_PORTS = (1024, 65535)
"""The ports below need a right this service does not have."""

_CUSTOM_EMOJI = re.compile(r"[0-9]{1,32}")

_ACCOUNT_KEY = re.compile(r"[a-z0-9-]+")
"""The form of a `[limit_accounts]` key: an account id. The ids themselves are not listed here,
so that a file naming an account of a later release still loads."""

_KEYS = frozenset().union(
    _TOP_LEVEL_KEYS,
    _PATH_KEYS,
    _LIMIT_KEYS,
    _CODEX_KEYS,
    _ROLLOVER_KEYS,
    _RESTART_KEYS,
    _PERMISSION_KEYS,
    _REMOTE_CONTROL_KEYS,
    _WORKTREE_KEYS,
    _TELEGRAM_KEYS,
    _TELEMETRY_KEYS,
    MODEL_DEFAULT_PROFILES,
)
"""Every name this schema has, of a table or a key: what a message may repeat from the file."""

_OPTIONAL_WORKTREE_KEYS = frozenset({"copy", "projects"})
"""Every `[worktrees]` key is optional: a file without the table copies the defaults."""

_NEVER_COPIED = re.compile(
    r"^(\.env(\..*)?|\.envrc|\.netrc|\.npmrc|\.pypirc|.*\.pem|\.venv|\.git)$", re.IGNORECASE
)
"""Path components a copy list may never name: secrets (`.env`, `.env.*`, `.envrc`, `.netrc`,
`.npmrc`, `.pypirc`, `*.pem`), an environment that belongs to one checkout (`.venv`), and git's
own state (`.git`). Case-insensitively, because a macOS disk opens `.ENV` as `.env`.

These are names only. Whether a listed path is a symlink out of the checkout is the copier's
to refuse when it copies, since only the tree can say."""

_CLAUDE_CONTEXT_BOUNDS = (1_000, 20_000_000)
"""How far a stated ceiling may stray before it is refused rather than clamped.

Wide, because which model the owner runs is not this project's business, and bounded anyway
because a zero divides and a value that could only be a typo should fail at load rather than
paint a confidently wrong percentage on every session row -- which is silent by construction,
and the failure this stage's risk flag names.
"""


def describe_schema_drift(path: Path) -> dict[str, object]:
    """Say how a config file differs from the schema this build requires, without raising.

    `load_config` answers one question -- may this process start -- and answers it by raising.
    That is right for `serve`, and wrong for `doctor`, which exists to be run *against* a
    config that cannot start anything. BL-029 was filed for the missing comparison; what the
    work found is that `doctor` had no `try/except ConfigError` at all, so the command an
    operator runs before trusting a deploy died in the same way the deploy did.

    This is deliberately a second, non-raising pass over the same schema rather than a
    refactor of `load_config` into something that collects errors. `load_config` is the
    security-relevant path -- it is what refuses a config carrying a token -- and rewriting
    its control flow to serve a reporting command would put the diagnosis and the gate in one
    function, where a future edit to the report can weaken the gate.

    Lives here rather than in `application/doctor.py` because the schema constants live here
    and DEC-015 forbids the `application` layer importing `remote_agents.config`
    (`tests/architecture/check_imports.py:79-82` enforces it). `bootstrap.py` is a permitted
    importer of both, so it is what carries the result across.

    The returned keys are **key names, never values.** A value can be anything the owner
    typed; a key name is drawn from the closed sets above. This matters because the result
    travels into the doctor report, and `application/health.py`'s `_safe_code` raises on
    anything outside `[a-z0-9_]+` -- which is why this lands in its own sub-dict rather than
    as a health reason.
    """
    report: dict[str, object] = {
        "readable": False,
        "unknown": [],
        "missing": [],
        "invalid": [],
        "detail": None,
        # The effective ceiling, and whether it was stated or defaulted. A *value* rather than a
        # key name, which the rule below otherwise forbids -- permitted here because it is not
        # anything the owner typed: it is an `int` that has already passed `_bounded_int`, or the
        # module's own default. It is reported because a wrong ceiling is silent by construction,
        # and this is the only one of its three warnings that reaches a host already deployed --
        # the shipped example and the generated comment both only reach a config being written.
        "claude_context_window": DEFAULT_CLAUDE_CONTEXT_WINDOW,
        "claude_context_window_stated": False,
        # The effective limits source, permitted as a value for the ceiling's reason: it is
        # drawn from `CLAUDE_LIMITS_SOURCES`, never typed free-form, or it is the default.
        "claude_limits_source": DEFAULT_CLAUDE_LIMITS_SOURCE,
    }
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE as error:
        # `UnicodeDecodeError` is a `ValueError`, not an `OSError`, so it was escaping both
        # here and in `load_config` below -- a truncated or wrongly-encoded config produced a
        # decode traceback rather than a diagnosis, from the command whose whole job is to
        # diagnose an unusable config. Reported by the Stage 2 gate evaluator, reproduced
        # against a file of raw bytes.
        report["detail"] = _unreadable(path, error)
        return report

    unknown: set[str] = set()
    missing: set[str] = set()
    for values, allowed, optional in _schema_sections(raw):
        unknown |= set(values) - allowed
        missing |= allowed - set(values) - optional
    report["unknown"] = sorted(unknown)
    report["missing"] = sorted(missing)
    limits = raw.get("limits")
    stated = isinstance(limits, dict) and "claude_context_window" in limits
    report["claude_context_window_stated"] = stated

    # A file can be structurally complete and still refuse to load -- an out-of-bounds int, a
    # relative path, a token-shaped key. Those are the other two of the three ways
    # `load_config` says no, and a check proven only on the missing-key case would leave
    # `doctor` crashing on the other two. `load_config` remains the authority on all three;
    # this only asks it, and records the answer instead of propagating it.
    try:
        # The effective figure comes from the load rather than from the raw file, so it is the
        # number the service will actually use -- bounds applied, default filled in.
        loaded = load_config(path)
        report["claude_context_window"] = loaded.claude_context_window
        report["claude_limits_source"] = loaded.claude_limits_source
    except ConfigError as error:
        report["detail"] = str(error)
        if not unknown and not missing:
            report["invalid"] = [str(error)]
        return report
    except OSError as error:
        # This function's whole contract is that it does not raise -- it exists because
        # `doctor` used to die on the input it is meant to diagnose. `load_config` converts
        # the OSErrors it anticipates into `ConfigError`, so this branch is for the ones it
        # does not: a filesystem that answers in a way neither function was written for.
        #
        # No such path is currently reachable, and the honest note is that this is contract
        # hardening rather than a fix for a demonstrated crash. A Stage 2 review argued
        # `_absolute_directory`'s `path.is_dir()` could surface `PermissionError` from an
        # unsearchable ancestor; on this interpreter it cannot -- `Path.is_dir()` swallows
        # EACCES and returns False, which becomes a caught `ConfigError` -- but that is a
        # property of `pathlib`'s error handling, not of anything stated here, and it has
        # changed between releases before. A guarantee that holds only because of an
        # unrelated module's current behaviour is worth one line to make it hold outright.
        report["detail"] = _unreadable(path, error)
        return report
    report["readable"] = True
    return report


def _schema_sections(
    raw: object,
) -> list[tuple[Mapping[str, object], set[str], frozenset[str]]]:
    """Pair each present section with the key set it is checked against, and its optional keys.

    The optional set rides along because drift is two questions, not one: a key outside
    `allowed` is *unknown* whatever else is true, while a key inside it is only *missing* if the
    schema actually requires it. Reporting `claude_context_window` as missing would tell every
    host deployed before it existed that it had drifted from a schema it satisfies.
    """
    if not isinstance(raw, dict):
        return []
    sections: list[tuple[Mapping[str, object], set[str], frozenset[str]]] = [
        (raw, _TOP_LEVEL_KEYS, _OPTIONAL_TOP_LEVEL_KEYS)
    ]
    for name, allowed, optional in (
        ("paths", _PATH_KEYS, frozenset()),
        # A retired key is in `allowed` so its presence is not drift, and in `optional` so its
        # absence is not either. `doctor` must send nobody to edit a file that is already right.
        (
            "limits",
            _LIMIT_KEYS | _RETIRED_LIMIT_KEYS,
            _OPTIONAL_LIMIT_KEYS | _RETIRED_LIMIT_KEYS,
        ),
        ("rollover", _ROLLOVER_KEYS, _OPTIONAL_ROLLOVER_KEYS),
        ("restart", _RESTART_KEYS, _OPTIONAL_RESTART_KEYS),
        ("remote_control", _REMOTE_CONTROL_KEYS, _OPTIONAL_REMOTE_CONTROL_KEYS),
        ("codex", _CODEX_KEYS, _OPTIONAL_CODEX_KEYS),
        ("worktrees", _WORKTREE_KEYS, _OPTIONAL_WORKTREE_KEYS),
        ("permissions", set(_PERMISSION_KEYS), _PERMISSION_KEYS),
        ("telegram", _TELEGRAM_KEYS, _OPTIONAL_TELEGRAM_KEYS),
        ("telemetry", _TELEMETRY_KEYS, _OPTIONAL_TELEMETRY_KEYS),
    ):
        section = raw.get(name)
        if isinstance(section, dict):
            sections.append((section, allowed, optional))
    return sections


def load_config(path: Path) -> AppConfig:
    """Load and validate the complete non-secret TOML configuration."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE as error:
        # The same class as the handler in `describe_schema_drift` above, and the reason this
        # one matters independently: `serve`, `tui` and `add-project` all reach here, and a
        # non-UTF-8 config crashed each of them with a decode traceback instead of the
        # `ConfigError` every other malformed-config path produces.
        # `from None` when the path is not one, deliberately breaking the exception chain:
        # `raise ... from error` keeps the cause, and Python prints the cause *above* the message
        # -- so a redacted "the path is not shown" was printed underneath a
        # `FileNotFoundError: … '<token>'` that showed it. Redacting a message while the
        # traceback repeats it is not redaction. When the file exists the path is a real path,
        # the cause is diagnostic, and it is kept.
        if path.exists():
            raise ConfigError(_unreadable(path, error)) from error
        raise ConfigError(_unreadable(path, error)) from None
    _require_exact_keys(raw, _TOP_LEVEL_KEYS, "root", _OPTIONAL_TOP_LEVEL_KEYS)
    codex = _mapping(raw.get("codex", {}), "codex")
    _require_exact_keys(codex, _CODEX_KEYS, "codex", _OPTIONAL_CODEX_KEYS)
    # Checked here so a bad value stops the start; a launch reads it by `read_permission_default`.
    _permission_preset(codex.get("default_permissions", "approve_for_me"))
    _permission_defaults(raw)
    paths = _mapping(raw["paths"], "paths")
    limits = _mapping(raw["limits"], "limits")
    rollover = _mapping(raw.get("rollover", {}), "rollover")
    _require_exact_keys(rollover, _ROLLOVER_KEYS, "rollover", _OPTIONAL_ROLLOVER_KEYS)
    restart = _mapping(raw.get("restart", {}), "restart")
    _require_exact_keys(restart, _RESTART_KEYS, "restart", _OPTIONAL_RESTART_KEYS)
    remote_control = _mapping(raw.get("remote_control", {}), "remote_control")
    _require_exact_keys(
        remote_control, _REMOTE_CONTROL_KEYS, "remote_control", _OPTIONAL_REMOTE_CONTROL_KEYS
    )
    telegram = _mapping(raw.get("telegram", {}), "telegram")
    _require_exact_keys(telegram, _TELEGRAM_KEYS, "telegram", _OPTIONAL_TELEGRAM_KEYS)
    agent_icons = _agent_icons(telegram.get("agent_icons", {}))
    telemetry = _mapping(raw.get("telemetry", {}), "telemetry")
    _require_exact_keys(telemetry, _TELEMETRY_KEYS, "telemetry", _OPTIONAL_TELEMETRY_KEYS)
    telemetry_port = (
        _bounded_int(telemetry["port"], "telemetry.port", *_TELEMETRY_PORTS)
        if "port" in telemetry
        else None
    )
    models = _model_defaults(_mapping(raw.get("models", {}), "models"), "models")
    efforts = _effort_defaults(_mapping(raw.get("efforts", {}), "efforts"), "efforts")
    limit_accounts = _limit_accounts(_mapping(raw.get("limit_accounts", {}), "limit_accounts"))
    if (moved := _moved_account(raw)) is not None:
        limit_accounts.setdefault(moved, "on")
        limits = {**limits, _MOVED_TO_ACCOUNT[0]: DEFAULT_OPENCODE_LIMITS_SOURCE}
    worktrees = _mapping(raw.get("worktrees", {}), "worktrees")
    _require_exact_keys(worktrees, _WORKTREE_KEYS, "worktrees", _OPTIONAL_WORKTREE_KEYS)
    _require_exact_keys(paths, _PATH_KEYS, "paths")
    _require_exact_keys(
        limits,
        _LIMIT_KEYS | _RETIRED_LIMIT_KEYS,
        "limits",
        _OPTIONAL_LIMIT_KEYS | _RETIRED_LIMIT_KEYS,
    )
    # `[worktrees.projects]` is keyed by project paths, not setting names: a project called
    # `token-bucket` names no secret, so those keys are left out of the walk.
    named = {**raw, "worktrees": {key: None for key in worktrees}} if worktrees else raw
    if any("token" in key.lower() or "secret" in key.lower() for key in _walk_keys(named)):
        raise ConfigError("TOML must not contain tokens or secrets")
    dev_root = _absolute_directory(paths["dev_root"], "paths.dev_root")
    registry_path = _absolute_path(paths["registry_path"], "paths.registry_path")
    database_path = _absolute_path(paths["database_path"], "paths.database_path")
    max_label_length = _bounded_int(limits["max_label_length"], "limits.max_label_length", 1, 40)
    project_page_size = _bounded_int(limits["project_page_size"], "limits.project_page_size", 1, 20)
    # Five seconds is a floor on self-inflicted load: every pass reads one pane *title* per
    # running Codex session, and drains the hook spool, on the same loop that long-polls
    # Telegram. Ten minutes is a ceiling on how long a native approval may stand before anyone
    # is told about it -- the owner is being asked a question, and a question nobody relays for
    # ten minutes has mostly stopped being worth relaying.
    #
    # Both bounds were argued from the pane-digest watch until 2026-08-30 -- a capture per
    # hookless session, and the staleness of "has produced no output since". Neither happens
    # now: nothing captures a pane, and hookless profiles are skipped by name. The numbers are
    # unchanged and the reasons are not, which is the more dangerous half of a retirement to
    # leave behind.
    activity_poll_seconds = _bounded_int(
        limits["activity_poll_seconds"], "limits.activity_poll_seconds", 5, 600
    )
    # `.get`, because this is the one key the schema does not require. An absent one is the
    # deployed shape on every host written before it existed, and the default is the owner's
    # stated figure rather than anything read off a provider (DEC-061).
    claude_context_window = _bounded_int(
        limits.get("claude_context_window", DEFAULT_CLAUDE_CONTEXT_WINDOW),
        "limits.claude_context_window",
        *_CLAUDE_CONTEXT_BOUNDS,
    )
    claude_context_window_stated = "claude_context_window" in limits
    claude_limits_source = _limits_source(
        limits.get("claude_limits_source", DEFAULT_CLAUDE_LIMITS_SOURCE)
    )
    cursor_limits_source = _cursor_limits_source(
        limits.get("cursor_limits_source", DEFAULT_CURSOR_LIMITS_SOURCE)
    )
    opencode_limits_source = _opencode_limits_source(
        limits.get("opencode_limits_source", DEFAULT_OPENCODE_LIMITS_SOURCE)
    )
    agy_limits_source = _agy_limits_source(
        limits.get("agy_limits_source", DEFAULT_AGY_LIMITS_SOURCE)
    )
    early_reset_notice = _early_reset_notice(
        limits.get("early_reset_notice", DEFAULT_EARLY_RESET_NOTICE)
    )
    resume_after_limit = _flag(
        limits.get("resume_after_limit", DEFAULT_RESUME_AFTER_LIMIT), "limits.resume_after_limit"
    )
    auto_rollover = _flag(
        rollover.get("auto_rollover", DEFAULT_AUTO_ROLLOVER), "rollover.auto_rollover"
    )
    mark_at = _mark_at(rollover.get("mark_at", {}))
    resume_interrupted = _flag(
        restart.get("resume_interrupted", DEFAULT_RESUME_INTERRUPTED), "restart.resume_interrupted"
    )
    agy_start_connected = _flag(
        remote_control.get("agy_start_connected", DEFAULT_START_CONNECTED),
        "remote_control.agy_start_connected",
    )
    worktree_copy = (
        _copy_list(worktrees["copy"], "worktrees.copy")
        if "copy" in worktrees
        else DEFAULT_WORKTREE_COPY
    )
    worktree_copy_by_project = _copy_lists_by_project(worktrees.get("projects", {}))
    return AppConfig(
        dev_root,
        registry_path,
        database_path,
        max_label_length,
        project_page_size,
        activity_poll_seconds,
        claude_context_window=claude_context_window,
        claude_context_window_stated=claude_context_window_stated,
        path=path,
        claude_limits_source=claude_limits_source,
        cursor_limits_source=cursor_limits_source,
        opencode_limits_source=opencode_limits_source,
        agy_limits_source=agy_limits_source,
        early_reset_notice=early_reset_notice,
        resume_after_limit=resume_after_limit,
        auto_rollover=auto_rollover,
        resume_interrupted=resume_interrupted,
        agy_start_connected=agy_start_connected,
        mark_at=mark_at,
        limit_accounts=limit_accounts,
        worktree_copy=worktree_copy,
        worktree_copy_by_project=worktree_copy_by_project,
        models=models,
        efforts=efforts,
        agent_icons=agent_icons,
        telemetry_port=telemetry_port,
    )


#: The three variables a supervisor may inject, named once because two readers now ask about
#: them: this loader, and the serve resolver that must tell "nothing injected these" apart
#: from "something injected them badly".
TELEGRAM_SECRET_VARIABLES = (
    "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN",
    "REMOTE_AGENTS_OWNER_USER_ID",
    "REMOTE_AGENTS_OWNER_CHAT_ID",
)


def load_secrets(
    environment: Mapping[str, str] | None = None, *, production: bool = True
) -> TelegramSecrets | None:
    """Load Telegram credentials from a mapping of variables, defaulting to the environment.

    No longer environment-only: the serve resolver also hands it a mapping parsed out of the
    private credential file, which is the only source a launchd host has.
    """
    values = os.environ if environment is None else environment
    names = TELEGRAM_SECRET_VARIABLES
    missing = [name for name in names if not values.get(name)]
    if missing:
        if production:
            raise ConfigError(f"missing required environment variables: {', '.join(missing)}")
        return None
    try:
        return TelegramSecrets(values[names[0]], int(values[names[1]]), int(values[names[2]]))
    except ValueError as error:
        raise ConfigError("owner identifiers must be integers") from error


def _copy_list(value: object, name: str) -> tuple[str, ...]:
    """A list of repo-relative paths a worktree may copy, refused whole on one bad entry."""
    if not isinstance(value, list):
        raise ConfigError(f"{name} must be a list of repo-relative paths")
    entries = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ConfigError(f"{name} entries must be non-empty strings")
        if entry != entry.strip() or any(not character.isprintable() for character in entry):
            raise ConfigError(f"{name} entries may not hold whitespace edges or control characters")
        parts = Path(entry).parts
        # `"."` has no parts at all, so it would pass every check below and name the whole
        # checkout -- `.env` and `.git` included.
        if not parts:
            raise ConfigError(f"{name} entries must name a path inside the checkout: {entry!r}")
        if Path(entry).is_absolute() or ".." in parts:
            raise ConfigError(f"{name} entries must stay inside the checkout: {entry!r}")
        if any(_NEVER_COPIED.match(part) for part in parts):
            raise ConfigError(f"{name} may not copy .env, .venv or anything under .git: {entry!r}")
        entries.append(entry)
    return tuple(entries)


def _copy_lists_by_project(value: object) -> dict[Path, tuple[str, ...]]:
    projects = _mapping(value, "worktrees.projects")
    lists = {}
    for key, entries in projects.items():
        project = Path(key).expanduser()
        if not project.is_absolute():
            raise ConfigError(f"worktrees.projects keys must be absolute project paths: {key!r}")
        lists[project] = _copy_list(entries, f"worktrees.projects.{key!r}")
    return lists


def _mapping(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    return value


def _require_exact_keys(
    values: Mapping[str, object],
    allowed: set[str],
    name: str,
    optional: frozenset[str] = frozenset(),
) -> None:
    unknown = set(values) - allowed
    missing = allowed - set(values) - optional
    if unknown or missing:
        raise ConfigError(f"{name} has unknown or missing keys: {sorted(unknown | missing)}")


def _limit_accounts(accounts: Mapping[str, object]) -> dict[str, str]:
    """`[limit_accounts]`: each provider account's switch, under its id."""
    return {account: _limit_account(account, value) for account, value in accounts.items()}


def _moved_account(raw: Mapping[str, object]) -> str | None:
    """The account whose switch this file still states as an agent's value, if it does."""
    key, account = _MOVED_TO_ACCOUNT
    limits = raw.get("limits")
    return account if isinstance(limits, dict) and limits.get(key) == account else None


def _limit_account(account: str, value: object) -> str:
    """Admit any account's text: which values an account has is its own declaration's to say.

    A refusal names the key and never the value, which could be a pasted account key.
    """
    if not _ACCOUNT_KEY.fullmatch(account):
        raise ConfigError(
            f"limit_accounts has a key that is not lower-case letters, digits and hyphens:"
            f" {account!r}"
        )
    if not isinstance(value, str):
        raise ConfigError(f"limit_accounts.{account} must be text in quotes")
    return value


def _walk_keys(value: object) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [key for key, nested in value.items() if isinstance(key, str)] + [
        key for nested in value.values() for key in _walk_keys(nested)
    ]


def _absolute_path(value: object, name: str) -> Path:
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ConfigError(f"{name} must be an absolute path")
    return path


def _absolute_directory(value: object, name: str) -> Path:
    path = _absolute_path(value, name)
    if not path.is_dir():
        raise ConfigError(f"{name} must be an existing directory")
    return path.resolve()


def _bounded_int(value: object, name: str, minimum: int, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


def _mark_at(value: object) -> dict[str, int]:
    """`[rollover] mark_at` as a profile-to-percentage table, refused by name otherwise."""
    low, high = MARK_AT_BOUNDS
    rule = f"rollover.mark_at maps a profile id to an integer from {low} to {high}"
    if not isinstance(value, dict):
        raise ConfigError(f"{rule}, as an inline table such as {{ claude = 80 }}")
    thresholds: dict[str, int] = {}
    for profile, figure in value.items():
        if profile not in MARK_AT_PROFILES:
            known = ", ".join(sorted(MARK_AT_PROFILES))
            raise ConfigError(f"{rule}; {profile!r} is not a profile ({known})")
        if isinstance(figure, bool) or not isinstance(figure, int) or not low <= figure <= high:
            raise ConfigError(f"{rule}; rollover.mark_at.{profile} is not one")
        thresholds[profile] = figure
    return thresholds


def _agent_icons(value: object) -> dict[str, str]:
    """`[telegram.agent_icons]` as a profile-to-emoji table, refused by name otherwise."""
    rule = "telegram.agent_icons maps a profile id to a custom emoji id, digits in quotes"
    if not isinstance(value, dict):
        raise ConfigError(f"{rule}, as a table")
    for profile, emoji in value.items():
        if profile not in MARK_AT_PROFILES:
            known = ", ".join(sorted(MARK_AT_PROFILES))
            raise ConfigError(f"{rule}; {profile!r} is not a profile ({known})")
        if not isinstance(emoji, str) or _CUSTOM_EMOJI.fullmatch(emoji) is None:
            raise ConfigError(f"{rule}; telegram.agent_icons.{profile} is not one")
    return dict(value)


def _flag(value: object, name: str) -> bool:
    """Admit a TOML boolean and nothing else: `1`, `0` and `"true"` are refused by name."""
    if not isinstance(value, bool):
        raise ConfigError(f"{name} must be true or false")
    return value


def _model_defaults(value: Mapping[str, object], section: str) -> dict[str, str]:
    """One `[models]` table: each profile id mapped to `own` or a valid model name."""
    defaults = {}
    for profile, stored in value.items():
        if profile not in MODEL_DEFAULT_PROFILES:
            raise ConfigError(f"{section}.{profile} is not a profile this schema knows")
        defaults[profile] = _model_default_value(stored, f"{section}.{profile}")
    return defaults


def _effort_defaults(value: Mapping[str, object], section: str) -> dict[str, str]:
    """One `[efforts]` table: each profile id mapped to `own` or a level it declares."""
    defaults = {}
    for profile, stored in value.items():
        if profile not in MODEL_DEFAULT_PROFILES:
            raise ConfigError(f"{section}.{profile} is not a profile this schema knows")
        defaults[profile] = _effort_default_value(profile, stored, f"{section}.{profile}")
    return defaults


def _model_default_value(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f'{name} must be a model name or "{MODEL_DEFAULT_OWN}"')
    if value == MODEL_DEFAULT_OWN:
        return value
    if value.startswith("-") or _MODEL_NAME.fullmatch(value) is None:
        raise ConfigError(
            f"{name} must be a model name of at most 100 letters, digits and . _ : / -"
            " and not starting with -"
        )
    return value


def _effort_default_value(profile: str, value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f'{name} must be an effort level or "{MODEL_DEFAULT_OWN}"')
    if value == MODEL_DEFAULT_OWN:
        return value
    levels = MODEL_DEFAULT_EFFORT_LEVELS.get(profile, ())
    if value not in levels:
        allowed = ", ".join(levels) if levels else "none"
        raise ConfigError(
            f'{name} must be "{MODEL_DEFAULT_OWN}" or a level this agent declares: {allowed}'
        )
    return value


def read_model_default(path: Path, profile: str) -> tuple[str | None, str | None]:
    """Read one profile's stored default model and effort from `config.toml`.

    Returns `(None, None)` for an absent table or key; a stored `own` is returned as written.
    Only this profile's values are validated here -- a bad value beside it belongs to the
    whole-file load, not to every other agent's launch. A bad value for this profile refuses
    with `ConfigError` naming its key, so a launch never sends an unchecked value.
    """
    if profile not in MODEL_DEFAULT_PROFILES:
        raise ConfigError(f"{profile!r} is not a profile this schema knows")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE as error:
        raise ConfigError("cannot read model defaults") from error
    models = _mapping(raw.get("models", {}), "models")
    efforts = _mapping(raw.get("efforts", {}), "efforts")
    model = models.get(profile)
    effort = efforts.get(profile)
    if model is not None:
        _model_default_value(model, f"models.{profile}")
    if effort is not None:
        _effort_default_value(profile, effort, f"efforts.{profile}")
    return model, effort


def _limits_source(value: object) -> str:
    """Admit one of `CLAUDE_LIMITS_SOURCES` and nothing else, naming both on refusal.

    Exact, case-sensitive, no aliases: a value that is nearly `usage-api` must not be read as
    a grant, and one that is nearly `status-line` must not silently become one either. Shared
    by the loader, the renderer and the one-key writer so the three cannot disagree about what
    is legal.
    """
    if not isinstance(value, str) or value not in CLAUDE_LIMITS_SOURCES:
        legal = " or ".join(f'"{source}"' for source in CLAUDE_LIMITS_SOURCES)
        raise ConfigError(f"limits.claude_limits_source must be {legal}")
    return value


def _early_reset_notice(value: object) -> str:
    """Admit one of `EARLY_RESET_NOTICES` and nothing else, naming them all on refusal."""
    if not isinstance(value, str) or value not in EARLY_RESET_NOTICES:
        legal = " or ".join(f'"{choice}"' for choice in EARLY_RESET_NOTICES)
        raise ConfigError(f"limits.early_reset_notice must be {legal}")
    return value


def _cursor_limits_source(value: object) -> str:
    """Admit one of `CURSOR_LIMITS_SOURCES` and nothing else, naming both on refusal.

    `_limits_source`'s rule for the other switch: exact, case-sensitive, no aliases, because a
    value that is nearly `usage-api` must not be read as a grant.
    """
    if not isinstance(value, str) or value not in CURSOR_LIMITS_SOURCES:
        legal = " or ".join(f'"{source}"' for source in CURSOR_LIMITS_SOURCES)
        raise ConfigError(f"limits.cursor_limits_source must be {legal}")
    return value


def _agy_limits_source(value: object) -> str:
    """Admit one of `AGY_LIMITS_SOURCES` and nothing else, naming both on refusal."""
    if not isinstance(value, str) or value not in AGY_LIMITS_SOURCES:
        legal = " or ".join(f'"{source}"' for source in AGY_LIMITS_SOURCES)
        raise ConfigError(f"limits.agy_limits_source must be {legal}")
    return value


def _opencode_limits_source(value: object) -> str:
    """Admit one of `OPENCODE_LIMITS_SOURCES` and nothing else, naming both on refusal."""
    if not isinstance(value, str) or value not in OPENCODE_LIMITS_SOURCES:
        legal = " or ".join(f'"{source}"' for source in OPENCODE_LIMITS_SOURCES)
        raise ConfigError(f"limits.opencode_limits_source must be {legal}")
    return value


#: What a freshly generated configuration starts at, and the values the shipped example has
#: carried since it was written. They are here rather than in the generator's caller because
#: the bounds that accept them are here: `_bounded_int` is what says 40 is a legal label length,
#: and a default living somewhere else could drift outside a bound nothing would re-check until
#: an operator's first `serve`.
DEFAULT_LIMITS: dict[str, int | str] = {
    "max_label_length": 40,
    "project_page_size": 10,
    "activity_poll_seconds": 30,
    "claude_context_window": DEFAULT_CLAUDE_CONTEXT_WINDOW,
    "claude_limits_source": DEFAULT_CLAUDE_LIMITS_SOURCE,
}

_LIMIT_COMMENTS: dict[str, str] = {
    "claude_limits_source": (
        "# Where the service reads a Claude session's rate-limit windows from. The default,\n"
        '# "status-line", is this project\'s own status-line hop and grants nothing new.\n'
        '# "usage-api" additionally lets the service read the OAuth token out of Claude\n'
        "# Code's credential file and call Anthropic's usage endpoint for the figures,\n"
        "# keeping the hop as its fallback. That is a credential read and an\n"
        "# outbound call the service otherwise never makes, which is why it is opt-in: set it\n"
        "# here, and nowhere else."
    ),
    "cursor_limits_source": (
        '# Whether the service reads Cursor\'s monthly usage at all. The default, "off", reads\n'
        '# nothing. "usage-api" lets the service read the login token out of the Cursor CLI\'s\n'
        "# own login file and call Cursor's server for the figures. That is a credential read\n"
        "# and an outbound call the service otherwise never makes, which is why it is opt-in."
    ),
    "opencode_limits_source": (
        "# Whether the service reads OpenCode's account-wide plan limits at all. The default,\n"
        '# "off", reads nothing. "usage-api" asks the already running OpenCode shared service\n'
        "# for its documented read-only limits route; that service uses its own Console\n"
        "# workspace login to contact opencode.ai. It never starts the service, reads or copies\n"
        "# that login, or changes provider settings. That is a read and a call the\n"
        "# service otherwise never makes, which is why it is opt-in."
    ),
    "agy_limits_source": (
        '# Whether the service reads Antigravity\'s account limits at all. The default, "off",\n'
        '# asks nothing. "usage-command" lets the service and the console each run\n'
        "# `agy usage`, at most once a minute, which calls Google with your login. It spends no\n"
        "# quota. That is a call out the service otherwise never makes, which is why it is opt-in."
    ),
    "claude_context_window": (
        "# The size of Claude's context window, in tokens. **This is your statement, not a\n"
        "# measurement.** Claude Code publishes no context ceiling anywhere this service can\n"
        "# read, so a session's context percentage can only come from a number you state here.\n"
        "# If it is wrong, every Claude row shows a confidently wrong percentage and nothing\n"
        "# else will say so; correct it here. Codex needs no equivalent -- it writes its own\n"
        "# window into its rollout. Uncomment and set it to see a context percentage on\n"
        "# Claude rows; leave it commented and those rows show a token count instead."
    ),
}
"""Prose the generated file carries, for the keys whose value is a *declaration*.

The only commented key, and it earns the machinery: the rest of `DEFAULT_LIMITS` are knobs with
safe defaults, while this one is the owner asserting a fact about their plan that nothing else
can check. Raised by this task's Tier-1 review, which observed that the explanation existed only
in `config/remote-agents.example.toml` -- a file this module's own docstring says is rendered
and never copied, so it reaches nobody the onboarding path onboards.
"""

_DEFAULTED_LIMITS: dict[str, int] = {"claude_context_window": DEFAULT_CLAUDE_CONTEXT_WINDOW}
"""Keys the generated file explains but writes commented out **when nothing chose the value**.

Writing the key at its own default would make `claude_context_window_stated` true on a config
the *generator* wrote, so the reader would stamp `declared` on a number no owner ever chose --
crediting them with a line this project typed. Commented, the explanation still lands where they
will find it and "stated" still means stated.

A caller who passes a *different* value has chosen one, so it is written live: `render_config`
is also how an onboarding flow records an answer the owner actually gave.
"""


def render_config(
    *,
    dev_root: Path,
    registry_path: Path,
    database_path: Path,
    limits: dict[str, int | str] | None = None,
) -> str:
    """Render a complete configuration for one host, checked against this build's own schema.

    **Rendered, never copied.** `config/remote-agents.example.toml` spells out `/home/user/dev`
    and a `/home/user/.claude/…` registry path, and the README has told operators to
    `install -m 600` it into place. That cannot work anywhere but this developer's own machine:
    `load_config` refuses a `paths.dev_root` that is not an existing directory, so a copied
    example fails on a macOS host at the first `serve` rather than at install time — on the
    platform the cross-platform installer exists to support.

    Lives beside the loader for `describe_schema_drift`'s reason: the closed key sets are here,
    `application/` may not import this module (DEC-015), and a renderer that restated the schema
    would be a second copy free to fall behind the first. Here it can be *checked* against it —
    the key sets below are the loader's own, so a key added to `_PATH_KEYS` and forgotten here
    raises when this function is called rather than producing a file that fails
    `_require_exact_keys` on an operator's host and nowhere else.

    The values are TOML basic strings, escaped. A home directory may legally hold a `"` or a
    `\\`, and both end or corrupt an unescaped one — the systemd adapter learned the same lesson
    about an apostrophe in `ExecStart` at the cost of a unit that would not start.
    """
    paths = {
        "dev_root": dev_root,
        "registry_path": registry_path,
        "database_path": database_path,
    }
    values = DEFAULT_LIMITS if limits is None else limits
    _require_exact_keys(paths, _PATH_KEYS, "generated paths")
    # No retired key here: a generated file is written fresh and must carry only what the
    # schema requires today. Tolerating one on load is compatibility; writing one would be
    # manufacturing the drift the retirement exists to absorb.
    _require_exact_keys(values, _LIMIT_KEYS, "generated limits", _OPTIONAL_LIMIT_KEYS)
    for key, value in paths.items():
        # **Values, not only key sets**, and the difference cost a second gate round. The first
        # version checked that every required key was present and nothing more, so
        # `--dev-root relative/tree` was written straight through -- and `load_config` refuses a
        # relative path, so the generator produced a config its own loader rejects for a second
        # time, through a different rule than the one just closed. A renderer whose whole purpose
        # is "the file this writes will load" has to be held to the loader's rules, not to half
        # of them.
        if not value.is_absolute():
            raise ConfigError(f"generated paths.{key} must be an absolute path: {value}")
    # The same rule for the one string-valued limit: the loader refuses anything outside the
    # closed set, so the renderer must too, or it writes a file its own loader rejects.
    if "claude_limits_source" in values:
        _limits_source(values["claude_limits_source"])
    if "cursor_limits_source" in values:
        _cursor_limits_source(values["cursor_limits_source"])
    if "opencode_limits_source" in values:
        _opencode_limits_source(values["opencode_limits_source"])
    if "agy_limits_source" in values:
        _agy_limits_source(values["agy_limits_source"])
    if "early_reset_notice" in values:
        _early_reset_notice(values["early_reset_notice"])
    # A bool is a legal value for the flag and nothing else: `_toml_value` spells one as
    # `true`, which the loader refuses for a count, so it is refused here instead.
    for key, value in values.items():
        if isinstance(value, bool) and key != "resume_after_limit":
            raise ConfigError(f"generated limits.{key} must be an integer, not a bool")
    rendered_paths = "\n".join(f"{key} = {_toml_string(paths[key])}" for key in sorted(paths))
    # A blank line before a commented key and nowhere else: separating every key would make the
    # file's own shape argue that each one needs reading, when only this one does.
    rendered_limits = "\n".join(
        f"\n{_LIMIT_COMMENTS[key]}\n# {key} = {_toml_value(values[key])}"
        if _DEFAULTED_LIMITS.get(key) == values[key]
        else f"\n{_LIMIT_COMMENTS[key]}\n{key} = {_toml_value(values[key])}"
        if key in _LIMIT_COMMENTS
        else f"{key} = {_toml_value(values[key])}"
        for key in sorted(values)
    )
    return f"[paths]\n{rendered_paths}\n\n[limits]\n{rendered_limits}\n"


def _toml_value(value: bool | int | str) -> str:
    """Render one limit the way its type demands: a bool as `true`/`false`, an integer bare, a
    string quoted and escaped.

    `bool` is an `int` to `isinstance` and `True` renders as `1` under `:d`, which the loader
    would then accept as a legal count -- so it is matched first and spelled as TOML spells it.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, int | str):
        raise ConfigError(
            f"generated limits must be integers or strings, not {type(value).__name__}"
        )
    return f"{value:d}" if isinstance(value, int) else _toml_string(value)


def _toml_string(value: Path | str) -> str:
    """Render one path or string as a TOML basic string, escaped the way TOML v1.0.0 requires.

    Only the escapes a filesystem path can actually need: a backslash, a double quote, and the
    control characters TOML refuses to carry raw. A newline in a directory name would otherwise
    end the line and leave the rest to be parsed as a further key — the same injection the
    systemd renderer refuses, arriving through a different format. A plain string takes the
    same road: the limits source is drawn from a closed set, but the escaping costs nothing and
    a renderer that trusted its input would be one edit away from not deserving to.
    """
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    escaped = "".join(
        character if character.isprintable() else f"\\u{ord(character):04X}" for character in text
    )
    return f'"{escaped}"'


def _table_header(table: str) -> re.Pattern[str]:
    return re.compile(rf"^\s*\[\s*{re.escape(table)}\s*\]\s*(?:#.*)?\r?\n?$")


_LIMITS_HEADER = _table_header("limits")
_ANY_HEADER = re.compile(r"^\s*\[")
_LINE_END = re.compile(r"\r?\n$")


def require_readable(path: Path) -> None:
    """Refuse a file that is there and cannot be read, or is not TOML.

    For a caller that shows a choice: the readers below then answer their default, and "off" on a
    screen would state what nobody read. A file that is not there states its defaults."""
    try:
        tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except _UNREADABLE as error:
        raise ConfigError(f"cannot read {path.name}: {error}") from error


def read_limits_choice(
    path: Path, key: str, allowed: Collection[str], default: str, *, table: str = "limits"
) -> str:
    """One limits switch as the file states it right now, or `default` when it cannot say.

    An agent's is a key of `[limits]`, a provider account's one of `[limit_accounts]`.

    Total on purpose, and lighter than `load_config`: a limits selector consults its switch on
    every account read (once a minute per surface), and a file that is missing, unreadable,
    not TOML, or states a value outside `allowed` answers `default` -- for every switch the
    one that reads nothing new -- rather than raising into a screen. It parses the TOML and
    reads one key; it does not validate the rest of the file, because a wrong `dev_root` is
    `serve`'s business and not a reason to start calling an API. `bootstrap`'s `doctor` line
    reads the loaded config instead, where a refused file is worth reporting.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return default
    section = raw.get(table)
    value = section.get(key) if isinstance(section, dict) else None
    if value is None and table == "limit_accounts" and key == _moved_account(raw):
        value = "on"
    return value if value in allowed else default


def read_early_reset_notice(path: Path) -> str:
    """The early-reset choice as the file states it right now, or the default when it cannot.

    Total, like `read_limits_choice`: a file that is missing, malformed, or states a
    value outside `EARLY_RESET_NOTICES` answers the default rather than raising into a pass.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return DEFAULT_EARLY_RESET_NOTICE
    limits = raw.get("limits") if isinstance(raw, dict) else None
    value = limits.get("early_reset_notice") if isinstance(limits, dict) else None
    return value if value in EARLY_RESET_NOTICES else DEFAULT_EARLY_RESET_NOTICE


def read_resume_after_limit(path: Path, *, when_unsure: bool = DEFAULT_RESUME_AFTER_LIMIT) -> bool:
    """The resume switch as the file states it right now; total, never raising.

    A well-formed `[limits]` table that does not mention the key states nothing, and that is
    the default -- on. Everything else that cannot be read as a stated bool -- a missing or
    unreadable file, a file that does not parse, no `[limits]` table, a value that is not
    `true` or `false` -- answers `when_unsure`.

    **Two callers, two directions.** The Settings rows draw the switch and take the default
    (`when_unsure` left on), as `read_limits_choice` does. The service types into a pane
    on this answer, so it asks with `when_unsure=False`: an owner who wrote `false` and then
    left the file half-edited must not be typed into.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return when_unsure
    limits = raw.get("limits") if isinstance(raw, dict) else None
    if not isinstance(limits, dict):
        return when_unsure
    if "resume_after_limit" not in limits:
        return DEFAULT_RESUME_AFTER_LIMIT
    value = limits["resume_after_limit"]
    return value if isinstance(value, bool) else when_unsure


def read_auto_rollover(path: Path) -> bool:
    """The auto-rollover switch as the file states it right now; total, never raising.

    Off for everything that is not a stated `true` under `[rollover]`: a missing or unreadable
    file, a file that does not parse, no `[rollover]` table, no key, a value that is not a bool.
    The default and the safe answer are the same here, so the Settings rows and the rollover
    pass need no second, stricter read the way the resume switch does.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return DEFAULT_AUTO_ROLLOVER
    rollover = raw.get("rollover") if isinstance(raw, dict) else None
    value = rollover.get("auto_rollover") if isinstance(rollover, dict) else None
    return value if isinstance(value, bool) else DEFAULT_AUTO_ROLLOVER


def read_resume_interrupted(path: Path, *, when_unsure: bool = DEFAULT_RESUME_INTERRUPTED) -> bool:
    """The restart-resume switch as the file states it right now; total, never raising.

    A file that parses and has no `[restart]` table, or a table without the key, states
    nothing, and that is the default -- on. Everything else that cannot be read as a stated
    bool -- a missing or unreadable file, a file that does not parse, a `restart` that is not a
    table, a value that is not `true` or `false` -- answers `when_unsure`.

    **Two callers, two directions**, as `read_resume_after_limit`: the Settings rows draw the
    default; the startup pass launches sessions on this answer and asks with
    `when_unsure=False`.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return when_unsure
    restart = raw.get("restart", {})
    if not isinstance(restart, dict):
        return when_unsure
    if "resume_interrupted" not in restart:
        return DEFAULT_RESUME_INTERRUPTED
    value = restart["resume_interrupted"]
    return value if isinstance(value, bool) else when_unsure


def read_start_connected(path: Path, key: str) -> bool:
    """One `[remote_control]` switch as the file states it right now; total, never raising.

    Off for everything that is not a stated `true`: a session is opened to the outside on this
    answer, so nothing that is in doubt may read as on.
    """
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return DEFAULT_START_CONNECTED
    section = raw.get("remote_control")
    return isinstance(section, dict) and section.get(key) is True


def _permission_preset(value: object, name: str = "codex.default_permissions") -> str:
    if not isinstance(value, str) or value not in PERMISSION_PRESETS:
        raise ConfigError(f"{name} must name a supported permission preset")
    return value


def permission_key(profile: str) -> tuple[str, str]:
    """The table and key that hold `profile`'s default launch preset.

    An agent with a table of its own keeps it there, as that table did before `[permissions]`
    existed; any other is a key of `[permissions]` under its profile id."""
    if profile in _TOP_LEVEL_KEYS:
        return profile, "default_permissions"
    return "permissions", profile


def _permission_defaults(raw: Mapping[str, object]) -> Mapping[str, object]:
    """`[permissions]`, checked whole: a misspelled agent would otherwise start unasked."""
    section = _mapping(raw.get("permissions", {}), "permissions")
    _require_exact_keys(section, set(_PERMISSION_KEYS), "permissions", _PERMISSION_KEYS)
    for key, value in section.items():
        _permission_preset(value, f"permissions.{key}")
    return section


def read_permission_default(path: Path, profile: str) -> str:
    """Read only this default; malformed or unavailable configuration refuses a launch.

    An absent key means the agent's own configuration, so an agent launches as it did before it
    had a preset. Codex's means `approve_for_me` (DEC-133)."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE as error:
        raise ConfigError("cannot read launch permissions") from error
    table, key = permission_key(profile)
    if table != profile:
        return _permission_preset(_permission_defaults(raw).get(key, "provider_default"))
    section = _mapping(raw.get(table, {}), table)
    _require_exact_keys(section, _CODEX_KEYS, table, _OPTIONAL_CODEX_KEYS)
    return _permission_preset(section.get(key, "approve_for_me"))


_CONFIG_VALUE_VALIDATORS = {
    key: partial(_permission_preset, name=".".join(key))
    for key in map(permission_key, MARK_AT_PROFILES)
}


def write_limits_key(path: Path, key: str, value: bool | str | int) -> None:
    """`write_config_key` for `[limits]`, where every switch before `[rollover]` lives."""
    write_config_key(path, "limits", key, value)


def write_config_key(path: Path, table: str, key: str, value: bool | str | int) -> None:
    """Serialize cooperating settings writers across the complete read/replace operation.

    The sibling lock is retained: unlinking it would let a waiting writer lock a different
    inode. Resolve symlinks first so aliases of one configuration share one lock. External
    editors need not take this advisory lock; the byte check detects edits before the
    rename, but cannot promise compare-and-swap against an editor racing the rename itself.
    """
    target = Path(os.path.realpath(path))
    descriptor = None
    try:
        descriptor = os.open(
            target.parent / f".{target.name}.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        )
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            raise ConfigError("configuration write lock is not an owner-only regular file")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        for write in _writes_of(target, table, key, value):
            _write_config_key_locked(target, *write)
    except OSError as error:
        if path.exists():
            raise ConfigError(_unreadable(path, error)) from error
        raise ConfigError(_unreadable(path, error)) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _writes_of(
    path: Path, table: str, key: str, value: bool | str | int
) -> tuple[tuple[str, str, bool | str | int], ...]:
    """One press as the writes it takes: itself, and `_MOVED_TO_ACCOUNT` where the file has it.

    The account's key goes first. A stop between the two then leaves a file whose account is
    stated and whose old value still reads as off; the other order would turn the account off.
    """
    press = (table, key, value)
    switch, account = _MOVED_TO_ACCOUNT
    if press[:2] not in {("limits", switch), ("limit_accounts", account)}:
        return (press,)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except _UNREADABLE:
        return (press,)  # and the write says why it cannot be made
    if _moved_account(raw) is None:
        return (press,)
    if table == "limit_accounts":
        return (press, ("limits", switch, DEFAULT_OPENCODE_LIMITS_SOURCE))
    stated = raw.get("limit_accounts")
    if isinstance(stated, dict) and account in stated:
        return (press,)
    return (("limit_accounts", account, "on"), press)


def _write_config_key_locked(path: Path, table: str, key: str, value: bool | str | int) -> None:
    """Rewrite one `key = value` line in `[table]` and preserve every other byte of the file.

    **Not a re-render.** `render_config` writes a fresh file for a host that has none; this
    writes one line into a file the owner may have annotated, reordered, or linked into place
    from a dotfiles tree, so that a surface can flip one switch without a hand edit (DEC-088:
    `config.toml` gains keys a surface writes, and no settings file; DEC-109 added the second,
    and Cursor's limits switch is the third).
    Re-rendering would honour the schema and destroy the owner's comments, which is the wrong
    trade for a switch that is flipped from a phone. The line is located textually, inside the
    `[limits]` header and before the next one; it is replaced in place when present and appended
    to the section when absent, and the file's trailing newline -- or its absence -- is kept as
    found.

    Refuses, with `ConfigError` and the file untouched: a key outside the limits schema (a
    retired key included -- nothing writes one back), a source outside its switch's closed set,
    a file that does not parse, and a file with no `[limits]` table. Then it refuses once more
    on its own output: the rewritten text is parsed with `tomllib` and the key read back before
    anything reaches the disk, because a writer that could corrupt the owner's config is worse
    than one that declines to touch it. And once more just before the replace: if the file's
    bytes are no longer the ones this edit was computed against -- the owner saved a hand-edit
    in the meantime -- the edit is refused rather than overwriting theirs, the check
    `hook_settings._refuse_if_changed_since_it_was_read` makes for the settings file.

    **`[rollover]`, `[restart]`, `[remote_control]`, `[models]`, `[efforts]` and
    `[limit_accounts]` are tables it may add.** Every key in them
    is optional (DEC-058), so a host written before one existed has no such table; the first flip
    appends the table and the key at the end of the file. `[limits]` is required, so a file
    without it is refused.

    Two shapes it declines by design. A commented-out `# key = ...` line is a comment and is
    left as it is; the active line is appended after it. A `[limits]` table holding a value
    whose continuation lines begin with `[` at column 0 (a multi-line array or string) cannot
    be re-scanned safely, so the flip is refused rather than risked -- a hand-written shape
    `render_config` never produces.

    Atomic and owner-only, the way the credential file is written: a sibling temporary opened
    `O_CREAT | O_EXCL` at 0600, filled, fsynced, then `os.replace`d over the **resolved** target
    so a symlinked config is written through rather than replaced by a regular file. The target
    keeps its own mode when that is not 0600 -- an operator who chose 0644 chose it, and one
    who took the owner's write bit away chose that too: a read-only file is refused, because a
    replace through the folder would ignore the mark the file carries. Stdlib only: this is a
    root-layer module and may not reach for an adapter.
    """
    validate = _CONFIG_VALUE_VALIDATORS.get((table, key))
    if validate is not None:
        rendered = _toml_value(validate(value))
    elif table == "rollover":
        if key not in _WRITTEN_ROLLOVER_KEYS:
            raise ConfigError(f"rollover.{key} is not a key this schema writes")
        rendered = _toml_value(_flag(value, f"rollover.{key}"))
    elif table == "restart":
        if key not in _RESTART_KEYS:
            raise ConfigError(f"restart.{key} is not a key this schema writes")
        rendered = _toml_value(_flag(value, f"restart.{key}"))
    elif table == "remote_control":
        if key not in _REMOTE_CONTROL_KEYS:
            raise ConfigError(f"remote_control.{key} is not a key this schema writes")
        rendered = _toml_value(_flag(value, f"remote_control.{key}"))
    elif table in ("models", "efforts"):
        if key not in MODEL_DEFAULT_PROFILES:
            raise ConfigError(f"{table}.{key} is not a profile this schema writes")
        if table == "models":
            rendered = _toml_value(_model_default_value(value, f"{table}.{key}"))
        else:
            rendered = _toml_value(_effort_default_value(key, value, f"{table}.{key}"))
    elif table == "limit_accounts":
        rendered = _toml_value(_limit_account(key, value))
    elif table != "limits" or key not in _LIMIT_KEYS:
        raise ConfigError(f"{table}.{key} is not a key this schema writes")
    elif key == "claude_limits_source":
        rendered = _toml_value(_limits_source(value))
    elif key == "cursor_limits_source":
        rendered = _toml_value(_cursor_limits_source(value))
    elif key == "opencode_limits_source":
        rendered = _toml_value(_opencode_limits_source(value))
    elif key == "agy_limits_source":
        rendered = _toml_value(_agy_limits_source(value))
    elif key == "early_reset_notice":
        rendered = _toml_value(_early_reset_notice(value))
    elif key == "resume_after_limit":
        rendered = _toml_value(_flag(value, f"limits.{key}"))
    elif isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"limits.{key} must be an integer")
    else:
        rendered = _toml_value(value)

    target = Path(os.path.realpath(path))
    try:
        original = target.stat()
        data = target.read_bytes()
        text = data.decode("utf-8")
        raw = tomllib.loads(text)
    except _UNREADABLE as error:
        if path.exists():
            raise ConfigError(_unreadable(path, error)) from error
        raise ConfigError(_unreadable(path, error)) from None
    if not original.st_mode & stat.S_IWUSR:
        raise ConfigError(
            f"refusing to write {table}.{key}: {path} is read-only; make it writable to change it"
        )
    if table == "limits" or table in raw:
        if not isinstance(raw.get(table), dict):
            raise ConfigError(f"{table} must be a TOML table")
        line = f"{key} = {rendered}"
        rewritten = (
            _replace_limits_line(text, key, line)
            if table == "limits"
            else _replace_table_line(text, table, key, line)
        )
    else:
        rewritten = _append_table(text, table, f"{key} = {rendered}")
    try:
        read_back = tomllib.loads(rewritten)[table][key]
    except (ValueError, RecursionError, KeyError, TypeError) as error:
        raise ConfigError(f"refusing to write {table}.{key}: the result would not load") from error
    if read_back != value:
        raise ConfigError(f"refusing to write {table}.{key}: the result does not read back")

    # A random suffix, never the pid: a temporary left by a killed process plus a reused pid
    # made `O_EXCL` refuse the next write for as long as the litter stood, and two flips racing
    # in one process (two threads, one pid) would collide on the same name.
    temporary = target.parent / f".{target.name}.{os.urandom(6).hex()}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        raise ConfigError(f"cannot write configuration: {error}") from error
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(rewritten.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
            mode = stat.S_IMODE(original.st_mode)
            if mode != 0o600:
                os.fchmod(handle.fileno(), mode)
        if target.read_bytes() != data:
            raise ConfigError(
                f"refusing to write {table}.{key}: {path} changed since it was read; run this again"
            )
        os.replace(temporary, target)
    except OSError as error:
        raise ConfigError(f"cannot write configuration: {error}") from error
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _append_table(text: str, table: str, line: str) -> str:
    """Add `[table]` holding one line at the end of the file, touching no earlier character.

    One blank line before the header. The file's line ending is borrowed, and a file that had no
    final newline still ends without one.
    """
    if not text:
        return f"[{table}]\n{line}\n"
    ending = "\r\n" if text.endswith("\r\n") else "\n"
    if text.endswith("\n"):
        return f"{text}{ending}[{table}]{ending}{line}{ending}"
    return f"{text}\n\n[{table}]\n{line}"


def _replace_limits_line(text: str, key: str, line: str) -> str:
    """`_replace_table_line` for `[limits]`."""
    return _replace_table_line(text, "limits", key, line)


def _replace_table_line(text: str, table: str, key: str, line: str) -> str:
    """Swap one key's value, or append its line, inside `[table]`, touching no other character.

    Split on `\\n` alone rather than `str.splitlines`, which also breaks on form feeds and the
    Unicode separators -- legal inside a TOML string, and a line split there would be a byte
    moved. The last line is kept without a terminator when the file has none, so that is what
    it gets back. A key on its own line keeps its own line ending; an appended one borrows the
    terminator of the line before it and, when that line was the file's unterminated last, the
    absence moves down with it. The key may stand in quotes, and keeps them.
    """
    lines = [f"{part}\n" for part in text.split("\n")]
    lines[-1] = lines[-1][:-1]
    if not lines[-1]:
        lines.pop()
    named = "(?:{0}|\"{0}\"|'{0}')".format(re.escape(key))
    key_line = re.compile(rf"^\s*{named}\s*=")
    # What stands before the value and after it is the owner's: an indent, a comment. A value of
    # another shape than one word or one plain string has its whole line replaced.
    parts = re.compile(
        rf"^(\s*{named}[ \t]*=[ \t]*)"
        r"""(?:"[^"\\]*"|'[^']*'|[^\s"'#\[{]+)([ \t]*(?:#.*)?)$"""
    )

    header = _LIMITS_HEADER if table == "limits" else _table_header(table)
    start = next((index for index, item in enumerate(lines) if header.match(item)), None)
    if start is None:
        raise ConfigError(
            f"cannot change {table}.{key}: the file needs a [{table}] line of its own,"
            " with one key on each line under it"
        )
    end = next(
        (index for index in range(start + 1, len(lines)) if _ANY_HEADER.match(lines[index])),
        len(lines),
    )
    for index in range(start + 1, end):
        if key_line.match(lines[index]):
            ending = _LINE_END.search(lines[index])
            kept = parts.match(_LINE_END.sub("", lines[index]))
            if kept:
                line = f"{kept.group(1)}{line.partition(' = ')[2]}{kept.group(2)}"
            lines[index] = line + (ending.group(0) if ending else "")
            return "".join(lines)

    last = next(
        (index for index in range(end - 1, start, -1) if lines[index].strip()),
        start,
    )
    ending = _LINE_END.search(lines[last])
    terminator = ending.group(0) if ending else "\n"
    if ending is None:
        lines[last] = lines[last] + "\n"
        lines.insert(last + 1, line)
    else:
        lines.insert(last + 1, line + terminator)
    return "".join(lines)
