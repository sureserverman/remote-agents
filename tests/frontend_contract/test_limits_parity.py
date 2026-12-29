"""Every fact the terminal's limits detail draws is also on the bot's `/limits`, and both
one-line summaries carry the same window.

One `limit_rows` result is handed to both renderers, so the two cannot differ in what they
were told, only in what they chose to say. Since the 0.76 limits redesign each surface has two
views, and the contract follows that split:

**The detail views carry every fact.** The terminal's is the pane with each row opened in turn
(Enter, R12); the bot's is `limits_pages`, the `/limits` screen. The facts are read off the
rows: a profile's row, an absence's phrase, each published window's label, bar and whole
percent (`full` at 100 or more), its reset countdown, its pace direction and points, the
borrowed source DEC-061 asks to be named, a stale reading's age, and each pool of Cursor's
month. The bot's half is asked of the agent's own section -- its bold name line and the lines
under it -- so a fact one agent shows cannot stand in for the same fact missing from another.

**The summaries carry `summary_window`.** The terminal's compact layout (R14) and the bot's
Sessions block (R16) are one line per agent, in row order, each with the same window's figures
and that window's own pace.

**No reading is not zero.** Neither surface draws a bar for a window an agent did not publish,
or for an agent with no reading (DEC-100 as amended by the redesign).

**Three things the pane draws are not owed by the bot**, and a test here asserts it withholds
the first two: the `┃` pace tick, the `expected` figure, and colour (DEC-106 as amended
2026-09-30). The wording stays each surface's own (DEC-043), so a fact is matched by its
figures and glyphs, never by a shared sentence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from html import unescape
from pathlib import Path

import pytest
from account_rows import MIXED_ROWS, agent_rows
from backends import SessionUseCaseDouble, backend_for, declared_limits
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.accounts.ollama_cloud import OllamaCloudReader
from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.adapters.agents.agy.limits_source import AgyLimitsSource
from remote_agents.adapters.agents.agy.usage import AgyUsageReader
from remote_agents.adapters.agents.opencode.usage import (
    OpenCodeAccountLimitsReader,
    OpenCodeLimitsSource,
)
from remote_agents.adapters.agents.registry import profile_names, provider_descriptors
from remote_agents.adapters.telegram.limits_block import limits_block, limits_pages
from remote_agents.adapters.tui.rows import limit_rows_content, limit_rows_lines, openable
from remote_agents.application.limit_accounts import LimitAccountSetting
from remote_agents.application.session_views import (
    LimitRow,
    LimitWindow,
    countdown,
    is_pooled,
    limit_rows,
    percent_gauge,
    summary_window,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import (
    AgentLimits,
    LimitsAbsence,
    LimitsNote,
    ResetGrant,
    ResetInventory,
    UsagePart,
    UsageWindow,
)
from remote_agents.ports.limit_account import AccountId, AccountLimits, Count, Money, RowLayout

PROFILES = tuple(ProfileId(name) for name in ("claude", "codex", "cursor-agent", "opencode", "agy"))

#: What each surface calls a provider's window kind. The label is a surface's word, so the
#: contract accepts either spelling and asks only that the window's line is named.
_KINDS = {
    "week": r"(?:wk|week)",
    "day": r"(?:1d|day)",
    "month": r"(?:mo|month)",
    "monthly": r"(?:mo|monthly)",
}


def _kind(label: str) -> str:
    return _KINDS.get(label, re.escape(label))


def _in(delta: timedelta) -> datetime:
    """A reset `delta` away, with a margin so the countdown does not tick down mid-test."""
    return datetime.now(UTC) + delta + timedelta(minutes=5)


def _readings() -> tuple[LimitRow, ...]:
    """Three live rows: two windows with a paced week, a week alone, and a pooled month."""
    return agent_rows(
        (
            AgentLimits(
                ProfileId("claude"),
                (
                    UsageWindow("5h", 34.0, _in(timedelta(hours=2))),
                    UsageWindow("week", 61.0, _in(timedelta(days=3))),
                ),
                stale_source="status-line cache",
            ),
            AgentLimits(ProfileId("codex"), (UsageWindow("week", 20.0, _in(timedelta(days=1))),)),
            AgentLimits(
                ProfileId("cursor-agent"),
                (
                    UsageWindow(
                        "month",
                        97.0,
                        _in(timedelta(days=12)),
                        parts=(UsagePart("cursor", 62.0, "Cursor"), UsagePart("other", 18.0)),
                    ),
                ),
                stale_source="Cursor API",
            ),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
        ),
        PROFILES,
    )


def _cursor(*windows: UsageWindow, **about: object) -> AgentLimits:
    return AgentLimits(ProfileId("cursor-agent"), windows, stale_source="Cursor API", **about)


def _month(percent: float, cursor: float, other: float) -> UsageWindow:
    return UsageWindow(
        "month",
        percent,
        _in(timedelta(days=12)),
        parts=(UsagePart("cursor", cursor, "Cursor"), UsagePart("other", other)),
    )


def _on_pace() -> tuple[LimitRow, ...]:
    """A week exactly where an even spend would be, beside a daily window ahead of its own."""
    return agent_rows(
        (
            AgentLimits(
                ProfileId("codex"),
                (
                    UsageWindow("5h", 12.0, _in(timedelta(hours=3))),
                    UsageWindow("week", 50.0, _in(timedelta(days=3, hours=12))),
                    UsageWindow("day", 90.0, _in(timedelta(hours=18))),
                ),
            ),
        ),
        (ProfileId("codex"),),
    )


def _stale() -> tuple[LimitRow, ...]:
    """Two readings two hours old: each is dated, and draws no countdown and no pace."""
    observed = datetime.now(UTC) - timedelta(hours=2, minutes=5)
    return agent_rows(
        (
            AgentLimits(
                ProfileId("codex"),
                (UsageWindow("week", 7.0, _in(timedelta(days=3))),),
                observed_at=observed,
                stale_source="rollout file",
            ),
            _cursor(_month(88.0, 41.0, 9.0), observed_at=observed),
        ),
        (ProfileId("codex"), ProfileId("cursor-agent")),
    )


def _pools_beside() -> tuple[LimitRow, ...]:
    """A pooled window beside another: `limit_rows` places nothing, so it is laid out by kind."""
    return agent_rows(
        (_cursor(_month(73.0, 62.0, 18.0), UsageWindow("week", 26.0)),),
        (ProfileId("cursor-agent"),),
    )


def _cursor_paced() -> tuple[LimitRow, ...]:
    """Cursor's month with its cycle start: both pools paced, the Cursor pool's in the slot."""
    resets = _in(timedelta(days=25))
    return agent_rows(
        (
            _cursor(
                UsageWindow(
                    "month",
                    14.0,
                    resets,
                    parts=(UsagePart("cursor", 29.0, "Cursor"), UsagePart("other", 2.0)),
                    starts_at=resets - timedelta(days=30),
                )
            ),
        ),
        (ProfileId("cursor-agent"),),
    )


def _antigravity(*, on: bool = True, signed_in: bool = True) -> tuple[LimitRow, ...]:
    """Antigravity's row as its own reader answers it, among the others' readings."""
    usage = Path(__file__).parents[1] / "provider_contract" / "fixtures" / "agy" / "usage.json"
    document = json.loads(usage.read_text())
    (bucket,) = document["command"]["data"]["groups"][0]["buckets"]
    bucket["reset_time"] = _in(timedelta(days=3, hours=4)).isoformat()
    said = (0, json.dumps(document).encode(), b"") if signed_in else (1, b"Please sign in", b"")
    reader = AgyUsageReader(locate=lambda: "/agy", run=lambda *_: said)
    source = AgyLimitsSource(lambda: "usage-command" if on else "off", reader)
    codex = AgentLimits(ProfileId("codex"), (UsageWindow("week", 20.0, _in(timedelta(days=1))),))
    return agent_rows((codex, source.limits()), PROFILES, switches=SWITCHES)


def _absences() -> tuple[LimitRow, ...]:
    """Every silence a row can have, and one provider that has no row at all."""
    return agent_rows(
        (
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
            AgentLimits(
                ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
            ),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
        ),
        PROFILES,
    )


def _cursor_through_grok() -> tuple[LimitRow, ...]:
    """After the Grok switch, once the Cursor login is unusable (DEC-160): Grok's own month,
    with no pool split, named as `Grok usage`, so neither surface passes it off as Cursor's."""
    return agent_rows(
        (
            AgentLimits(
                ProfileId("cursor-agent"),
                (UsageWindow("month", 9.9, _in(timedelta(days=20))),),
                stale_source="Grok usage",
            ),
        ),
        (ProfileId("cursor-agent"),),
    )


def _grok_unreadable() -> tuple[LimitRow, ...]:
    """Grok's usage could not be read (signed out, timed out, partial): unreadable, no bar."""
    return agent_rows(
        (
            AgentLimits(
                ProfileId("cursor-agent"),
                absence=LimitsAbsence.UNREADABLE,
                stale_source="Grok usage",
            ),
        ),
        (ProfileId("cursor-agent"),),
    )


def _spent() -> tuple[LimitRow, ...]:
    """A five-hour window at its limit beside a paced week: `full`, and no pace in the slot."""
    return agent_rows(
        (
            AgentLimits(
                ProfileId("codex"),
                (
                    UsageWindow("5h", 100.0, _in(timedelta(minutes=41))),
                    UsageWindow("week", 71.0, _in(timedelta(days=3))),
                ),
            ),
        ),
        (ProfileId("codex"),),
    )


def _opencode_windows() -> tuple[UsageWindow, ...]:
    return (
        UsageWindow("rolling", 12.0, _in(timedelta(hours=1))),
        UsageWindow("weekly", 61.0, _in(timedelta(days=2))),
        UsageWindow("monthly", 40.0, _in(timedelta(days=10))),
        UsageWindow("Console budget", 25.0, _in(timedelta(days=5))),
    )


def _opencode_account() -> tuple[LimitRow, ...]:
    return agent_rows(
        (
            AgentLimits(
                ProfileId("opencode"),
                _opencode_windows(),
                observed_at=datetime.now(UTC),
                stale_source="OpenCode API",
                live=True,
            ),
        ),
        (ProfileId("opencode"),),
    )


def _opencode_stale() -> tuple[LimitRow, ...]:
    observed = datetime.now(UTC) - timedelta(hours=2, minutes=5)
    return agent_rows(
        (
            AgentLimits(
                ProfileId("opencode"),
                _opencode_windows(),
                observed_at=observed,
                stale_source="OpenCode API",
                live=True,
            ),
        ),
        (ProfileId("opencode"),),
    )


def _opencode_off_beside_unknown() -> tuple[LimitRow, ...]:
    return agent_rows(
        (
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
            AgentLimits(
                ProfileId("opencode"),
                absence=LimitsAbsence.NOT_REPORTED,
                note=LimitsNote.OFF,
            ),
        ),
        (ProfileId("codex"), ProfileId("opencode")),
    )


#: Each provider's declared limits switch, as `Backend.limit_accounts` carries it.
SWITCHES = declared_limits(claude=object(), cursor_agent=object(), opencode=object(), agy=object())


def _opencode_withheld() -> tuple[LimitRow, ...]:
    """The switch on the value this host cannot read: what the shipped source answers."""

    class Never:
        def limits(self) -> AgentLimits:
            return AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.UNQUALIFIED)

        def read(self, _query: object) -> None: ...

    source = OpenCodeLimitsSource(lambda: "usage-api", OpenCodeAccountLimitsReader(), Never())
    return agent_rows((source.limits(),), (ProfileId("opencode"),), switches=SWITCHES)


def _ollama(*windows: UsageWindow) -> tuple[LimitRow, ...]:
    """The Ollama Cloud account's own row (DEC-200), not live."""
    return _account_row(
        AccountLimits(
            AccountId("ollama-cloud"),
            windows,
            observed_at=datetime.now(UTC),
            stale_source="Ollama API",
        )
    )


def _account_row(reading: AccountLimits) -> tuple[LimitRow, ...]:
    """The row a composition draws for a registered provider account."""
    (setting,) = [
        LimitAccountSetting(a.id, a.name, a.layout, a.switch, object())
        for a in account_descriptors()
        if a.id == reading.account
    ]
    return limit_rows((reading,), (setting,))


def _ollama_legacy() -> tuple[LimitRow, ...]:
    """The shape the owner's account answered on 2026-12-19: session and weekly limits."""
    return _ollama(
        UsageWindow("5h", 54.51, _in(timedelta(hours=1))),
        UsageWindow("week", 59.12, _in(timedelta(days=2))),
    )


def _ollama_monthly() -> tuple[LimitRow, ...]:
    """Ollama's documented monthly allowance: one month, paced over its own period."""
    return _ollama(
        UsageWindow(
            "month",
            27.5,
            _in(timedelta(days=10)),
            starts_at=_in(timedelta(days=-20)),
        ),
    )


def _counted(*figures: Count | Money, **about: object) -> tuple[LimitRow, ...]:
    """An account that states a count and dollars, under cells it names."""
    account = AccountId("counted")
    reading = AccountLimits(
        account, figures=figures, stale_source="Counting API", key_label="Pi's key", **about
    )
    return limit_rows((reading,), (LimitAccountSetting(account, "Counted", RowLayout.CELLS),))


_FREE = Count("free today", 312, 1000, _in(timedelta(hours=4)), "free requests used today")


def _count_and_dollars() -> tuple[LimitRow, ...]:
    spent = (Money("today", 0.12, None), Money("month", 1234.5, None))
    return _counted(_FREE, Money("credit", 2.4, 10.0), *spent)


def _dollars_alone() -> tuple[LimitRow, ...]:
    observed = datetime.now(UTC) - timedelta(hours=2, minutes=5)
    return _counted(Money("credit", 2.4, None), observed_at=observed)


def _one_of_each() -> tuple[LimitRow, ...]:
    """A fixed row with a note, one whose month is nearer its limit than its two columns, a
    silent one, and a pooled one read between them."""
    now = datetime.now(UTC)
    grants = (ResetGrant("Weekly", 2, now + timedelta(days=20), True),)
    return agent_rows(
        (
            AgentLimits(
                ProfileId("claude"),
                (
                    UsageWindow("5h", 34.0, _in(timedelta(hours=2))),
                    UsageWindow("week", 61.0, _in(timedelta(days=3))),
                ),
                inventory=ResetInventory(now, "usage API", 2, grants, True),
            ),
            _cursor(_month(76.0, 76.0, 4.0)),
            AgentLimits(
                ProfileId("codex"),
                (
                    UsageWindow("5h", 12.0, _in(timedelta(hours=1))),
                    UsageWindow("week", 48.0, _in(timedelta(days=4))),
                    UsageWindow("month", 71.0, _in(timedelta(days=12))),
                ),
                reports_reset_inventory=True,
            ),
            AgentLimits(ProfileId("agy"), absence=LimitsAbsence.NO_READING),
        ),
    )


def _plain(markup: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", markup))


def _telegram(rows: tuple[LimitRow, ...], width: int) -> str:
    """The bot's `/limits` as the owner reads it: markup removed, entities decoded."""
    return _plain("\n".join(limits_pages(rows)))


def _telegram_groups(rows: tuple[LimitRow, ...]) -> dict[str, str]:
    """Each agent's own section on `/limits`, keyed by its bold name.

    A section is the bold name's line (its notes follow the name) and the lines under it, up to
    the next bold name.
    """
    groups: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in "\n".join(limits_pages(rows)).split("\n"):
        named = re.match(r"<b>([^<]+)</b>", line)
        if named:
            current = groups.setdefault(unescape(named.group(1)), [])
            current.append(_plain(line))
        elif line.strip():
            assert current is not None, f"a line with no agent over it: {line}"
            current.append(_plain(line))
    return {name: "\n".join(lines) for name, lines in groups.items()}


def _tui(rows: tuple[LimitRow, ...], width: int) -> str:
    """The pane closed, then once with each row it can open opened."""
    renders = [limit_rows_content(rows, width)] + [
        limit_rows_content(rows, width, expanded=row.account) for row in rows if openable(row)
    ]
    return "\n".join(content.plain for contents in renders for content in contents)


def _owner(text: str, names: list[str]) -> str | None:
    """The account a line starts with: its whole name, or the name cut with `…`."""
    for name in sorted(names, key=len, reverse=True):
        if re.match(rf"{re.escape(name)}(?: |$)", text):
            return name
        cut = re.match(r"(\S[^…]*)…", text)
        if cut and name.startswith(cut.group(1)):
            return name
    return None


def _tui_groups(rows: tuple[LimitRow, ...], width: int) -> dict[str, str]:
    """Each agent's own lines in the terminal render, keyed by profile, as `_telegram_groups`
    keys the bot's sections -- the pane closed, then once with each row it can open opened.

    A line that starts with an agent's name (whole, or cut with `…`) starts its section; an
    opened row's block lines are that row's; any other line belongs to the section above it,
    except the wide table's column headers, which are indented past the name column and name
    no agent.
    """
    accounts = {row.shown: row.account for row in rows}
    groups: dict[str, list[str]] = {account: [] for account in accounts.values()}
    renders = [limit_rows_lines(rows, width)] + [
        limit_rows_lines(rows, width, expanded=row.account) for row in rows if openable(row)
    ]
    for lines in renders:
        current: str | None = None
        for line in lines:
            text = line.content.plain
            if line.block is not None:
                groups[line.block].append(text)
                continue
            owner = line.account or accounts.get(_owner(text, list(accounts)) or "")
            if owner is not None:
                current = owner
            elif text.startswith("    "):
                continue
            if current is not None:
                groups[current].append(text)
    return {profile: "\n".join(lines) for profile, lines in groups.items()}


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


def _wrapped(words: str) -> str:
    """The words, however a narrow pane broke its lines between them."""
    return r"\s+".join(re.escape(word) for word in words.split())


def _figure(window: LimitWindow) -> str:
    return "full" if window.percent >= 100 else rf"(?<!\d){window.percent}%"


def _facts(rows: tuple[LimitRow, ...]) -> Iterator[tuple[str, str, dict[str, str]]]:
    """Each fact in `rows`, as (its agent, what it is, the pattern that finds it per surface).

    The bot's pattern is searched in that agent's own section, and is stricter where the spec
    fixes its line: a window is its label, its bar, then its percent.
    """

    def both(pattern: str) -> dict[str, str]:
        return {"telegram": pattern, "tui": pattern}

    for row in rows:
        if row.absence:
            yield row.account, f"{row.absence!r}", both(_wrapped(row.absence))
        if row.switch is not None:
            for label in row.switch.others:
                yield row.account, f"could be {label}", both(_wrapped(label))
        # DEC-061 names where a number came from; an absence has no number, and the terminal
        # opens only a row with a reading (R12). The bot may still name the failed source.
        if row.borrowed is not None and not row.silent:
            yield row.account, f"via {row.borrowed}", both(_wrapped(f"via {row.borrowed}"))
        if row.key is not None:
            yield row.account, f"with {row.key}", both(_wrapped(row.key))
        for amount in row.amounts:
            yield row.account, f"{amount.label}: {amount.full}", both(_wrapped(amount.full))
        if row.stale_for is not None:
            yield row.account, f"as of {row.stale_for}", both(re.escape(f"as of {row.stale_for}"))
        if row.banked is not None:
            held = row.banked.total
            said = "unavailable" if row.banked.unavailable else f"{held} resets"
            yield (
                row.account,
                f"banked: {said}",
                {
                    "telegram": "Banked resets unavailable"
                    if row.banked.unavailable
                    else "No banked resets"
                    if held == 0
                    else rf"{held} banked reset",
                    "tui": rf"banked\s+{re.escape(said)}",
                },
            )
        pooled = is_pooled(row)
        for window in row.windows:
            where = window.label if window.name is None else f"{window.name} pool"
            label = _kind(window.label) if window.name is None else re.escape(window.name)
            yield (
                row.account,
                f"{where}: label, bar and {window.percent}%",
                {
                    "telegram": (
                        rf"(?m)^{label} +{percent_gauge(window.percent)} +{_figure(window)}"
                    ),
                    "tui": _figure(window),
                },
            )
            if window.counted is not None:
                yield row.account, window.counted, both(_wrapped(window.counted))
            left = countdown(row, window)
            if left is not None:
                # The bot says a pooled row's one shared reset on its name line (DEC-117); the
                # pane's wide table puts it under the header's `↻`, its stacked layout after `↻ `.
                yield (
                    row.account,
                    f"{where}: resets in {left}",
                    {
                        "telegram": re.escape(f"resets in {left}" if pooled else f"↻ {left}"),
                        "tui": rf"(?<![\w]){re.escape(left)}(?![\w])",
                    },
                )
            if window.pace_delta is None:
                continue
            if window.pace_delta == 0:
                said, points = "on pace", "on pace"
            else:
                arrow = "▲" if window.pace_delta > 0 else "▼"
                said = f"pace {arrow} {abs(window.pace_delta)}"
                points = rf"{arrow} {abs(window.pace_delta)}\b"
            # The terminal words the pace of the row's one pace cell in its slot, and of every
            # paced window in the opened row.
            if window.pace_delta == 0:
                worded = "on pace"
            else:
                over = "over" if window.pace_delta > 0 else "under"
                worded = rf"(?:{points}|\b{abs(window.pace_delta)} points {over}\b)"
            yield (
                row.account,
                f"{where}: {said}",
                {"telegram": points, "tui": worded},
            )


def _missing(
    rows: tuple[LimitRow, ...],
    surface: str,
    width: int,
    drawn: tuple[LimitRow, ...] | None = None,
) -> list[str]:
    """Every fact of `rows` that `surface` does not show, named by its agent.

    `drawn` is what the surface is given to draw, `rows` by default; a test of this test draws
    something else and asks whether the difference is caught.
    """
    drawn = rows if drawn is None else drawn
    if surface != "telegram":
        sections = _tui_groups(drawn, width)
        absent = [f"{row.account}: its row" for row in rows if not sections.get(row.account)]
        return absent + [
            f"{profile}: {name}"
            for profile, name, patterns in _facts(rows)
            if re.search(patterns[surface], sections.get(profile, "")) is None
        ]
    accounts = {row.shown: row.account for row in drawn}
    groups = {accounts.get(name, name): text for name, text in _telegram_groups(drawn).items()}
    absent = [f"{row.account}: its row" for row in rows if row.account not in groups]
    profiles = [row.account for row in rows]
    extra = [f"{name}: a row nothing asked for" for name in groups if name not in profiles]
    return (
        absent
        + extra
        + [
            f"{profile}: {name}"
            for profile, name, patterns in _facts(rows)
            if re.search(patterns[surface], groups.get(profile, "")) is None
        ]
    )


SCENARIOS = {
    "readings": _readings,
    "on pace": _on_pace,
    "stale": _stale,
    "pools beside": _pools_beside,
    "cursor paced": _cursor_paced,
    "absences": _absences,
    "spent": _spent,
    "cursor through grok": _cursor_through_grok,
    "grok unreadable": _grok_unreadable,
    "opencode account": _opencode_account,
    "opencode stale": _opencode_stale,
    "antigravity": _antigravity,
    "antigravity signed out": partial(_antigravity, signed_in=False),
    "opencode withheld": _opencode_withheld,
    "ollama cloud, legacy": _ollama_legacy,
    "ollama cloud, monthly": _ollama_monthly,
    "one of each": _one_of_each,
    "a count and dollars": _count_and_dollars,
    "dollars alone": _dollars_alone,
    "six accounts": lambda: MIXED_ROWS,
}

#: The terminal's stacked layout and its one-line layout. The bot has one layout, so the width
#: is the terminal's alone.
WIDTHS = (38, 120)


@pytest.mark.parametrize("surface, render", SURFACES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_limits_parity_every_fact_is_on_each_surface(
    scenario: str, width: int, surface: str, render
) -> None:
    rows = SCENARIOS[scenario]()
    text = render(rows, width)

    missing = _missing(rows, surface, width)

    assert not missing, f"{surface} does not show:\n  " + "\n  ".join(missing) + f"\n\n{text}"


def test_limits_parity_the_scenarios_carry_every_kind_of_fact() -> None:
    """The contract is only as wide as its rows, so their width is asserted, not assumed."""
    names = [
        f"{profile}: {name}"
        for build in SCENARIOS.values()
        for profile, name, _patterns in _facts(build())
    ]

    for kind in (
        "'no reading yet'",
        "'unreadable'",
        "'OpenCode limits: withheld, see Settings'",
        "opencode: could be off",
        "resets in",
        "week: pace ▲",
        "week: pace ▼",
        "week: on pace",
        "day: pace ▲",
        "Cursor pool: label, bar and 62%",
        "other pool: label, bar and 18%",
        "Cursor pool: pace ▲",
        "other pool: pace ▼",
        "month: label, bar and 73%",
        "5h: label, bar and 100%",
        "claude: via status-line cache",
        "codex: via rollout file",
        "codex: as of 2h",
        "cursor-agent: as of 2h",
        "cursor-agent: via Grok usage",
        "opencode: via OpenCode API",
        "opencode: as of 2h",
        "rolling: label, bar and 12%",
        "Console budget: label, bar and 25%",
        "month: label, bar and 71%",
        "claude: banked: 2 resets",
        "codex: banked: unavailable",
        "counted: 312 of 1,000 free requests used today · 688 left",
        "counted: credit: $7.60 left of $10 · $2.40 spent",
        "counted: credit: $2.40 spent",
        "counted: month: $1,234 spent",
        "counted: with Pi's key",
    ):
        assert any(kind in name for name in names), f"no scenario carries: {kind}"


@pytest.mark.parametrize("surface, _render", SURFACES)
@pytest.mark.parametrize("width", WIDTHS)
def test_limits_parity_a_surface_that_omits_an_amount_is_caught(
    width: int, surface: str, _render
) -> None:
    rows = _count_and_dollars()
    (row,) = rows
    for at, amount in enumerate(row.amounts):
        fewer = (replace(row, amounts=row.amounts[:at] + row.amounts[at + 1 :]),)
        assert _missing(rows, surface, width, drawn=fewer) == [
            f"counted: {amount.label}: {amount.full}"
        ]


def test_limits_parity_a_fact_on_one_agent_does_not_stand_in_for_another() -> None:
    """The bot's half is section-scoped: a page that drops one agent's source is caught."""
    rows = _readings()
    pages = "\n".join(limits_pages(rows))
    assert pages.count("via Cursor API") == 1
    dropped = pages.replace(" · via Cursor API", "")

    assert "via Cursor API" in _telegram_groups(rows)["cursor-agent"]
    groups = {}
    current = None
    for line in dropped.split("\n"):
        named = re.match(r"<b>([^<]+)</b>", line)
        if named:
            current = groups.setdefault(named.group(1), [])
        if current is not None:
            current.append(_plain(line))
    assert "via" not in "\n".join(groups["cursor-agent"])
    assert "via status-line cache" in "\n".join(groups["claude"])


def test_limits_parity_the_terminal_does_not_let_one_agent_s_fact_stand_in_for_another() -> None:
    """The terminal's half is agent-scoped too: a source drawn only on another agent's lines
    is reported missing (red if the terminal half still searches the whole render)."""
    rows = _readings()
    assert [row.borrowed for row in rows if row.account == "cursor-agent"] == ["Cursor API"]
    swapped = tuple(
        replace(row, borrowed="Cursor API")
        if row.account == "claude"
        else replace(row, borrowed=None)
        if row.account == "cursor-agent"
        else row
        for row in rows
    )

    for width in WIDTHS:
        assert "via Cursor API" in _tui(swapped, width), width
        missing = _missing(rows, "tui", width, drawn=swapped)
        assert "cursor-agent: via Cursor API" in missing, (width, missing)
        assert "claude: via status-line cache" in missing, (width, missing)
    assert not _missing(rows, "tui", 38) and not _missing(rows, "tui", 120)


@pytest.mark.parametrize("surface, render", SURFACES)
@pytest.mark.parametrize("width", WIDTHS)
def test_limits_parity_neither_surface_says_what_the_other_withholds(
    width: int, surface: str, render
) -> None:
    """A pooled window's total, a stale reading's countdown and pace, a row that never reports."""
    readings = render(_readings(), width)
    assert "97%" not in readings, "the pooled window's total is drawn"
    assert "│" not in readings, "the pools are still drawn as one split bar"
    stale = render(_stale(), width)
    assert "88%" not in stale, "the pooled window's total is drawn"
    # The wide table's header marks its countdown column with `↻` whatever the rows hold.
    assert re.search(r"↻ \S|[▲▼┃]", stale) is None, "a stale reading still counts down or paces"
    assert re.search(r"(?<!\w)(?:3d|12d)(?!\w)", stale) is None, "a stale reading counts down"
    assert "opencode" not in render(_absences(), width), "a provider with no limits has a row"
    opencode_stale = render(_opencode_stale(), width)
    assert re.search(r"↻ \S|[▲▼┃]", opencode_stale) is None, (
        "a stale OpenCode reading still counts down or paces"
    )
    assert re.search(r"(?<!\w)(?:1h|2d|10d|5d)(?!\w)", opencode_stale) is None
    off = render(_opencode_off_beside_unknown(), width)
    assert "opencode" not in off and "off in Settings" not in off, "an account that is off"
    assert "codex" in off and "unreadable" in off
    assert "agy" not in render(_antigravity(on=False), width)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_limits_parity_every_view_keeps_the_rows_in_the_one_order(scenario: str) -> None:
    """The order is `limit_rows`': red if a renderer moves a row, or draws one the other lacks."""
    rows = SCENARIOS[scenario]()
    names = [row.shown for row in rows]

    assert list(_telegram_groups(rows)) == names
    for width in WIDTHS:
        lines = [line.content.plain for line in limit_rows_lines(rows, width)]
        assert [owner for line in lines if (owner := _owner(line, names))] == names, lines
    for surface in ("telegram", "tui"):
        lines = _summary_lines(rows, surface)
        assert [_owner(line, names) for line in lines] == names, lines


def test_limits_parity_the_month_is_in_the_resting_pane_and_on_the_phone() -> None:
    rows = _one_of_each()
    drawn = [line.content.plain for line in limit_rows_lines(rows, 73)]
    codex = next(at for at, line in enumerate(drawn) if line.startswith("codex"))

    assert re.fullmatch(r"  month +[█┃░]{28,}  71%  \d+d  ▲ \d+ over", drawn[codex + 1]), drawn
    assert re.search(r"(?m)^mo +█+░+ +71%", _telegram_groups(rows)["codex"])


@pytest.mark.parametrize("surface, render", SURFACES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("scenario", [name for name in SCENARIOS if name != "six accounts"])
def test_limits_parity_no_reading_draws_no_bar(scenario: str, width: int, surface: str, render):
    """An unpublished window and an agent with no figure are never an empty bar (R8). The six
    accounts are left out: two of them really have spent nothing."""
    text = render(SCENARIOS[scenario](), width)

    assert re.search(rf"(?<![█░┃]){percent_gauge(0)}(?![█░┃])", text) is None, text


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_limits_parity_the_bot_draws_no_tick_and_no_expected_figure(scenario: str) -> None:
    """The carve-out, asserted: the phone line has room for the direction and the points."""
    rows = SCENARIOS[scenario]()
    for text in (_telegram(rows, 0), _plain(limits_block(rows))):
        assert "┃" not in text and re.search(r"\bexp\b|% of the", text) is None, text


# --- the summaries: one line per agent, `summary_window`'s figures on both ----------------


def _summary_lines(rows: tuple[LimitRow, ...], surface: str) -> list[str]:
    if surface == "telegram":
        return [_plain(line) for line in limits_block(rows).split("\n")[1:]]
    return [content.plain for content in limit_rows_content(rows, 34, compact=True)]


@pytest.mark.parametrize("surface", ("telegram", "tui"))
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_each_summary_line_carries_its_summary_window(scenario: str, surface: str) -> None:
    rows = SCENARIOS[scenario]()
    lines = _summary_lines(rows, surface)

    assert len(lines) == len(rows), lines
    for row, line in zip(rows, lines, strict=True):
        shown = summary_window(row)
        if shown is None and row.amounts:
            assert row.amounts[0].short in line and (row.stale_for or "") in line, line
            continue
        if shown is None:
            assert row.absence_beside_name and row.absence_beside_name[:5] in line, line
            continue
        assert re.search(_figure(shown), line), (row.account, line)
        others = [w for w in row.windows if w is not shown and w.percent != shown.percent]
        assert not any(re.search(_figure(w), line) for w in others), (row.account, line)
        if row.stale_for is not None:
            assert f"as of {row.stale_for}" in line and percent_gauge(shown.percent) not in line
            continue
        if shown.percent >= 100:
            assert "■" in line, line
        elif shown.pace_delta is not None:
            delta = shown.pace_delta
            mark = "=" if delta == 0 else f"{'▲' if delta > 0 else '▼'}{abs(delta)}"
            assert line.rstrip().endswith(mark), (row.account, line)
        else:
            assert re.search("[▲▼=■]", line) is None, (row.account, line)


def test_banked_inventory_groups_reach_both_surfaces_even_without_windows(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        today = datetime.now(UTC)
        first = today + timedelta(days=20)
        second = first + timedelta(days=1)
        grants = (
            ResetGrant("Weekly", 1, second, True),
            ResetGrant("Weekly", 2, first, True),
            ResetGrant("Weekly", 1, first, True),
            ResetGrant("Full", 1, None, True),
            ResetGrant("Session", 1, None, False),
        )
        inventory = ResetInventory(today - timedelta(days=2), "usage API", 7, grants, False)
        rows = agent_rows((AgentLimits(ProfileId("claude"), inventory=inventory),))
        pages = limits_pages(rows, budget=150)
        assert len(pages) > 1
        assert all(len(page.encode("utf-16-le")) // 2 <= 150 for page in pages)
        first_day = first.astimezone().strftime("%b")
        # A narrow pane wraps an opened row at its spaces (R12), so words are read across lines.
        for raw in (_plain("\n".join(pages)), _tui(rows, 75), _tui(rows, 30)):
            text = " ".join(raw.split())
            for words in ("Weekly × 3", first_day, "no expiry", "unknown", "1 more"):
                assert words in text, (words, text)
            assert text.index("Weekly × 3") < text.index("no expiry") < text.index("unknown")
    finally:
        monkeypatch.undo()
        time.tzset()


def _every_state(profile: ProfileId) -> tuple[AgentLimits, ...]:
    """One reading of each kind a limits row can be drawn from, for one profile."""
    old = datetime.now(UTC) - timedelta(hours=2, minutes=5)
    windows = (UsageWindow("5h", 34.0, _in(timedelta(hours=2))), _month(97.0, 62.0, 18.0))
    return (
        AgentLimits(profile, windows, stale_source="Cursor API"),
        AgentLimits(profile, windows, stale_source="Cursor API", observed_at=old),
        AgentLimits(profile, reports_reset_inventory=True, absence=LimitsAbsence.NO_READING),
        AgentLimits(profile, absence=LimitsAbsence.UNREADABLE, note=LimitsNote.SIGN_IN),
        *(
            AgentLimits(profile, absence=absence)
            for absence in LimitsAbsence
            if absence is not LimitsAbsence.NOT_REPORTED
        ),
    )


@pytest.mark.parametrize("profile", PROFILES, ids=str)
def test_no_limits_text_calls_an_agent_by_its_stored_id_where_it_has_a_name(
    profile: ProfileId,
) -> None:
    """Every state, every layout, both surfaces, with the names the providers declare (red if
    either renderer prints `row.account`). `cursor-agent` runs Grok, and the owner reads that.
    Only the two one-line forms cut a name longer than their column, with `…`."""
    names = profile_names()
    name = names[str(profile)].lower()
    for reading in _every_state(profile):
        rows = agent_rows((reading,), (profile,), names)
        drawn = {
            "terminal": "\n".join(_tui(rows, width) for width in WIDTHS),
            "terminal, compact": "\n".join(_summary_lines(rows, "tui")),
            "bot, /limits": _telegram(rows, 0),
            "bot, summary": _plain(limits_block(rows)),
        }
        for surface, text in drawn.items():
            cut = re.search(r"^\W*(\w{6,})…", text, re.MULTILINE)
            cut = cut if surface in ("terminal, compact", "bot, summary") else None
            shown = name in text or (cut is not None and name.startswith(cut.group(1)))
            assert shown, (surface, text)
            assert "cursor-agent" not in text, (surface, text)


def test_a_lapsed_login_and_the_switch_beside_it_both_say_grok() -> None:
    signed_out = AgentLimits(
        ProfileId("cursor-agent"), absence=LimitsAbsence.UNREADABLE, note=LimitsNote.SIGN_IN
    )
    rows = agent_rows((signed_out,), (ProfileId("cursor-agent"),), profile_names())
    (spec,) = (
        descriptor.limits_source
        for descriptor in provider_descriptors()
        if str(descriptor.profile_id) == "cursor-agent"
    )

    assert "sign in to grok" in _tui(rows, 120)
    assert "sign in to grok" in _telegram(rows, 0)
    assert spec.title == "Grok limits"
    assert "calls Cursor" in spec.labels["usage-api"], "the on label still names whose server"


def test_an_account_with_no_key_says_where_to_set_one_and_names_no_agent() -> None:
    """ "sign in to opencode" sent the owner wrong."""
    rows = _account_row(OllamaCloudReader(()).limits())

    for drawn in (_tui(rows, 120), _telegram(rows, 0)):
        assert "no key found, set one in Settings" in drawn
        assert "sign in" not in drawn


def test_a_one_line_row_whose_switch_would_fill_it_says_so_beside_the_agent_s_name() -> None:
    """At 80 columns with a scroll bar the console's line has 25 cells (red if the switch's title
    comes first: the cut then takes the word that says what is wrong)."""
    rows = _opencode_withheld()
    (console,) = [line.content.plain for line in limit_rows_lines(rows, 25, compact=True)]
    (bot,) = _plain(limits_block(rows)).splitlines()[1:]
    for line in (console, bot):
        assert "withheld, see" in line and line.startswith("open"), line


def test_the_opened_row_lists_what_else_the_switch_can_be_and_not_what_it_is() -> None:
    labels = SWITCHES[AccountId("opencode")].spec.labels
    (withheld,) = _opencode_withheld()

    assert withheld.switch is not None
    assert withheld.switch.others == (labels["off"],)


@pytest.mark.parametrize(
    "absence, note",
    [
        (LimitsAbsence.UNREADABLE, None),
        (LimitsAbsence.NO_READING, None),
        (LimitsAbsence.UNREADABLE, LimitsNote.SIGN_IN),
    ],
)
def test_a_silence_no_switch_would_end_points_at_none(absence, note) -> None:
    reading = AgentLimits(ProfileId("opencode"), absence=absence, note=note)
    (row,) = agent_rows((reading,), (ProfileId("opencode"),), switches=SWITCHES)

    assert row.switch is None and "Settings" not in (row.absence or "")


async def test_both_surfaces_hand_their_switches_to_the_rows() -> None:
    """Red if a surface builds its rows without them, or draws an account that is off."""
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    async def limits() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.UNQUALIFIED),
            AgentLimits(
                ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
            ),
        )

    offered = (ProfileAvailability("opencode", True),)
    wired = backend_for(
        sessions=SessionUseCaseDouble(),
        projects=object(),
        refresh_catalogue=tuple,
        limits=limits,
        limit_accounts=SWITCHES,
    )
    bot = build_private_bot(7, 11, backend=wired, profiles=offered)
    app = RemoteAgentsTui(
        TuiContext(backend=wired, profiles=offered, attach_argv=lambda _id: ("tmux",))
    )

    phone = _plain((await bot.sessions.limits_reply()).text)
    assert "OpenCode limits: withheld, see Settings" in phone and "grok" not in phone.lower()
    async with app.run_test(size=(160, 48)) as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        await app.screen._reload_limits()
        for redraw in (lambda: None, app.screen._tick_limit_ages):
            redraw()
            drawn = " ".join(" ".join(str(o.prompt) for o in pane.options).split())
            assert "OpenCode limits: withheld, see Settings" in drawn, drawn
            assert "grok" not in drawn.lower(), drawn


def test_the_bot_names_the_source_that_could_not_be_read() -> None:
    """Not owed by the contract (an absence has no number to attribute), but said: after the
    Grok switch it tells the owner which of DEC-160's two sources failed. The terminal shows
    `unreadable` alone, as it has for `Cursor API` since 2026-09-30."""
    section = _telegram_groups(_grok_unreadable())["cursor-agent"]

    assert "via Grok usage" in section and "unreadable" in section
