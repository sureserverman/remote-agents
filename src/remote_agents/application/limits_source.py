"""The two places Claude's limits can come from: what each is called, and what a press does.

A sibling of `remote_control_default.py` next door, with the same shape -- a title, a label per
state, and a cycle one press advances -- and one difference that governs the wording. That row
changes *how a provider behaves*; this one changes *what this project does with the owner's
credential*. Turning it to the API means the service reads Claude's stored credential and makes
an outbound call to Anthropic on a timer, which is a consequence no part of the surface can
show afterwards. So the label carries it, in the row itself, rather than leaving it to a
docstring or to the runbook (GDEC-SEC-001's rule that a security-relevant choice is recorded
where it is made).

**The labels are chosen here and nowhere else**, for DEC-007's reason: both surfaces render
this row -- the terminal's Settings screen and the bot's `/settings` -- and a second table that
happened to agree is exactly the drift the decision exists to end.

**The values are restated rather than imported.** `application/` may not import
`remote_agents.config` (ARCH-02), and `CLAUDE_LIMITS_SOURCES` lives there because which
spellings the operator's schema accepts is configuration knowledge. So the two strings appear
here a second time, and `test_the_limits_source_words_cover_exactly_the_config_s_closed_set`
pins the sets equal rather than trusting them to stay so -- the same arrangement
`adapters/agents/claude/limits_source.py` already makes for the single literal it needs.
"""

from __future__ import annotations

#: What the fact itself is called. Named for the provider, exactly as
#: `REMOTE_CONTROL_DEFAULT_TITLE` and `HOST_REMOTE_CONTROL_TITLE` are: Settings carries two
#: Claude rows and a Codex one, and a bare "Limits source" on that screen names none of them.
LIMITS_SOURCE_TITLE = "Claude limits source"

#: What each source is called on screen.
#:
#: *status line* is the hop this project owns (DEC-089) and grants nothing new -- Claude Code
#: already hands it the windows, and the hop only writes them down. It is the default, so its
#: label is the short one: a default that explained itself at length would imply the owner had
#: chosen something.
#:
#: The API label is long on purpose and says the two things a press cannot show afterwards --
#: that it reads the owner's credential, and that it calls Anthropic. "usage API" alone would
#: make both an invisible consequence of a keypress, on the one row of this screen whose *on*
#: state does something outside this machine.
LIMITS_SOURCE_LABELS: dict[str, str] = {
    "status-line": "status line",
    "usage-api": "usage API (reads your Claude credential, calls Anthropic)",
}

#: The cycle, written as the order the owner walks it. Two members, so a second press returns
#: and the row needs no third state to reach every one it has. The hop is first because it is
#: the default and the one a press should always be able to get back to in one move.
_CYCLE: tuple[str, ...] = ("status-line", "usage-api")


def next_limits_source(current: str) -> str:
    """What one press advances to from `current`.

    Total, and answering an unknown value with the **default** rather than raising or keeping
    it -- the same answer `config.read_claude_limits_source` gives that value, so a
    `config.toml` written by a later version cannot make this the one place an unknown source
    survives a press. Never answers `current` for a value in the set: a press that redrew an
    identical row would read to the owner as a control that does not work.

    Deliberately unlike `next_remote_control_default`, which raises on a value outside its
    three. That one takes a domain enum, where an unknown member really is a programming error;
    this one takes whatever a hand-edited TOML file happened to contain, where it is Tuesday.
    """
    index = _CYCLE.index(current) if current in _CYCLE else -1
    return _CYCLE[(index + 1) % len(_CYCLE)]


#: What Cursor's switch is called. Named for the provider like the Claude row, and not "source":
#: Cursor has one place its limits can be read from, so the choice is whether to read at all.
CURSOR_LIMITS_SOURCE_TITLE = "Cursor limits"

#: What each state is called. Off is the default, so its label is the short one. The on label
#: says the two things the row cannot show afterwards, as the Claude row's API label does.
CURSOR_LIMITS_SOURCE_LABELS: dict[str, str] = {
    "off": "off",
    "usage-api": "on (reads your Cursor login, calls Cursor)",
}

#: What turning it on is asked with, on both surfaces. It names the outbound call and the local
#: login token, because on is the one state of this row that does something outside this
#: machine with a credential this project does not own. Turning it off asks nothing.
CURSOR_LIMITS_CONFIRM_QUESTION = (
    "Turn on Cursor limits?\n"
    "This service will read the login token the Cursor CLI keeps on this machine and send it "
    "to Cursor's server to ask for your usage, at most once a minute from each surface. "
    "It never changes or refreshes that token. Once that login is unusable, it runs "
    "`cursor-agent --version`, and if that is Grok, `cursor-agent usage --json`, which uses "
    "and may renew Grok's own login. "
    "Nothing is read or sent while this is off."
)

#: The confirm row's label. It names the direction, so the row reads alone.
CURSOR_LIMITS_CONFIRM_LABEL = "Yes, turn on Cursor limits"

#: The value that needs the question above before it is written.
CURSOR_LIMITS_ON = "usage-api"

_CURSOR_CYCLE: tuple[str, ...] = ("off", "usage-api")


def next_cursor_limits_source(current: str) -> str:
    """What one press advances to from `current`: `next_limits_source`'s rule for this switch.

    Total. From an unknown value the press lands on off, the default. The port's read never
    hands one over: `config.read_cursor_limits_source` already reads an unknown value as off.
    """
    index = _CURSOR_CYCLE.index(current) if current in _CURSOR_CYCLE else -1
    return _CURSOR_CYCLE[(index + 1) % len(_CURSOR_CYCLE)]


#: What OpenCode's switch is called. Named for the provider like the siblings.
OPENCODE_LIMITS_SOURCE_TITLE = "OpenCode limits"

#: What each state is called. Off is the default; the on label names both consequences.
OPENCODE_LIMITS_SOURCE_LABELS: dict[str, str] = {
    "off": "off",
    "usage-api": "on (unqualified: no measured sample; limits stay withheld)",
}

#: What turning it on asks with, on both surfaces. It names the unqualified state first, then
#: the local service read and the provider call that service would make, because neither is
#: visible after the press.
OPENCODE_LIMITS_CONFIRM_QUESTION = (
    "Turn on OpenCode limits?\n"
    "The OpenCode metered shape has no authorized measured sample yet, so readings remain "
    "unqualified and are withheld from normal decisions. Once qualified, this service would ask "
    "the running OpenCode shared service for your OpenCode Go allowance and Console budgets, at "
    "most once a minute from each surface. That OpenCode service uses the Console workspace "
    "login it already holds and contacts opencode.ai. This service never reads or copies that "
    "login, never starts the shared service, and changes no OpenCode setting. Nothing is read "
    "or sent while this is off."
)

#: The confirm row's label.
OPENCODE_LIMITS_CONFIRM_LABEL = "Yes, turn on OpenCode limits"

#: The value that needs the question above before it is written.
OPENCODE_LIMITS_ON = "usage-api"

_OPENCODE_CYCLE: tuple[str, ...] = ("off", "usage-api")


def next_opencode_limits_source(current: str) -> str:
    """What one press advances to from `current`: `next_limits_source`'s rule for this switch."""
    index = _OPENCODE_CYCLE.index(current) if current in _OPENCODE_CYCLE else -1
    return _OPENCODE_CYCLE[(index + 1) % len(_OPENCODE_CYCLE)]
