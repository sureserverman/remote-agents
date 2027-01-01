"""What an agent has spent — its context window, and its plan's rate-limit windows.

Separate from `agent_activity` on purpose, and the difference is where the number comes from.
An activity is **pushed**: a hook fires, the spool records it, the drain turns it into a
message the owner is interrupted with. Usage is **pulled**: nobody reports it, it is read off
the provider's own working files at the moment a screen asks, and it is never news — a context
window that has grown is not an event worth a phone buzzing, it is a fact worth showing to
someone who has already opened the session.

That is also why nothing here is persisted. DEC-013 clause (2) says what a payload or a pane
carries is rendered and never stored; this is the same rule reached from the other side, and
for a stronger reason — a stored token count is stale the moment the agent takes another turn,
so storing it would be building a cache whose only guarantee is that it disagrees with the
thing it caches.

**Every field is optional, and that is the design rather than defensiveness.** The providers
disagree about what they write down, and the disagreement is not small: Codex records its
context *and* both rate-limit windows in its own rollout; Claude records its context but not
its limits; Cursor records neither. A type that made any of this required would force an
adapter to invent a number for a provider that does not publish one, which is the single thing
a usage reader must never do. Absent is a renderable answer; a guess is not.
"""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from datetime import datetime
from enum import Enum
from math import isfinite
from pathlib import Path

from remote_agents.domain.models import ProfileId


@dataclass(frozen=True, slots=True)
class ContextWindow:
    """How much of a conversation's context the agent is currently carrying.

    `limit_tokens` is the model's window when the provider states it and `None` when it does
    not. Claude's transcript records what each turn *used* and never what the ceiling was, so
    the percentage that would make the number legible is exactly the part that is missing —
    presentation handles that by showing the count alone rather than by assuming a ceiling
    from a model name, which would be wrong the first time the owner switched models.
    """

    used_tokens: int | None
    """The count in use, or None for an agent that states its share alone (Antigravity draws
    `ctx 5%` and no count): then `reported_percent` is set, and no count is made up from it."""

    limit_tokens: int | None = None
    limit_declared: bool = False
    """Whether the ceiling was *stated* by the owner rather than published by the provider.

    The two are not the same claim and must not read the same. Codex writes
    `model_context_window` into its own rollout, so its denominator is measured; Claude publishes
    none, so its denominator is whatever the owner declared in config -- or, on a host that has
    stated nothing, this project's default. DEC-061's rule is that a figure this service did not
    measure says so out loud, which is why `AgentUsage.stale_source` exists for the borrowed
    limits; this is the same rule reaching the other borrowed number.

    Without it `556k of 1.0M · 56%` and `184k of 258k · 71%` render identically while one
    denominator is an assertion and the other is a measurement.
    """

    reported_percent: float | None = None
    """The share in use as the provider itself reported it, or `None` when this is a count.

    Claude Code hands its status line the percentage it computes for the conversation, and the
    status-line hop keeps it per managed session (DEC-146). When it is set the figure is the
    provider's own -- not an estimate over a declared ceiling -- and `used_fraction` is exactly
    it, rather than a re-division of tokens derived from it.
    """

    seen_at: datetime | None = None
    """When this was read off the agent's own screen, or `None` for a figure it wrote down.

    A screen reading is inferred (DEC-107): the agent drew the figures and never reported them,
    and a screen that stops drawing them leaves the last ones standing. So it carries the moment
    it was seen, and presentation says both.
    """

    def __post_init__(self) -> None:
        if self.used_tokens is None and self.reported_percent is None:
            raise ValueError("a context reading states a count, a share, or both")
        if self.used_tokens is not None and self.used_tokens < 0:
            raise ValueError("a context window cannot have used negative tokens")
        if self.limit_tokens is not None and self.limit_tokens < 1:
            raise ValueError("a context limit must be positive when it is known")
        if self.reported_percent is not None and not 0 <= self.reported_percent <= 100:
            raise ValueError("a reported context percentage runs from 0 to 100")

    @property
    def provider_reported(self) -> bool:
        """Whether the share is the provider's own figure rather than this service's estimate."""
        return self.reported_percent is not None

    @property
    def used_fraction(self) -> float | None:
        """The share of the window in use, or None when the ceiling is not known."""
        if self.reported_percent is not None:
            return self.reported_percent / 100
        if self.limit_tokens is None or self.used_tokens is None:
            return None
        return self.used_tokens / self.limit_tokens


@dataclass(frozen=True, slots=True)
class SessionSpend:
    """What one session used from its start, in the agent's own figures. Numbers only.

    One meaning for every agent (docs/acceptance-session-spend.md): **in** is what the model read
    for the first time, cache writes with it and cache reads not, since each request reads the
    whole conversation again. **Out** is all it wrote, reasoning included. Helpers are counted.
    """

    tokens_in: int
    tokens_out: int
    cost_usd: float | None = None
    """In US dollars, or None for an agent that states no cost. It is never worked out here."""

    cost_estimated: bool = False
    """The agent itself calls its cost an estimate, not what anybody is billed."""

    def __post_init__(self) -> None:
        if self.tokens_in < 0 or self.tokens_out < 0:
            raise ValueError("a session cannot have used negative tokens")
        if self.cost_usd is None:
            return
        if not isfinite(self.cost_usd) or self.cost_usd < 0:
            raise ValueError("a session's cost is a finite amount, not below zero")
        if self.cost_usd and not (self.tokens_in or self.tokens_out):
            raise ValueError("a session with a cost has used tokens")


@dataclass(frozen=True, slots=True)
class UsagePart:
    """One pool inside a window that the provider meters as separate pools.

    Cursor's month is the case: its own models and every other model each have a percentage
    *of their own pool*, so the two do not add up to the window's figure and neither is a share
    of it. `label` is the pool in the owner's words, as `UsageWindow.label` is the window.
    """

    label: str
    used_percent: float
    title: str | None = None
    """How a line labelled on its own names this pool, when the provider's word for it is a
    proper noun (Cursor's own models are "Cursor"); None writes `label`. Declared by the
    provider's reader, so no shared module keeps a table of provider names (DEC-122)."""

    def __post_init__(self) -> None:
        if not self.label or self.label != self.label.strip():
            raise ValueError("a usage part needs a trimmed, non-empty label")
        if not 0 <= self.used_percent <= 100:
            raise ValueError("a usage part percentage must fall between 0 and 100")


@dataclass(frozen=True, slots=True)
class UsageWindow:
    """One of a plan's rate-limit windows, as the provider itself reports it.

    `label` is the provider's own window in the owner's words — "5h", "week" — rather than a
    duration this project derived, because the two providers that publish windows do not use
    the same ones and a normalised vocabulary would have to invent a mapping between plans it
    cannot see.

    `used_percent` is a percentage and not a fraction, matching what both sources emit, so no
    adapter has to remember which of the two conventions this type wanted.
    """

    label: str
    used_percent: float
    resets_at: datetime | None = None
    parts: tuple[UsagePart, ...] = ()
    """The window's separately metered pools, or empty for a window that has one figure."""
    starts_at: datetime | None = None
    """When the window opened, where the provider says. Only a window that states it can be
    paced over its own length (DEC-117): Cursor's month is 28 to 31 days, so its length is
    read from its two ends rather than guessed from the label. Last, and defaulted, so a
    positional window keeps meaning what it meant."""

    def __post_init__(self) -> None:
        if not self.label or self.label != self.label.strip():
            raise ValueError("a usage window needs a trimmed, non-empty label")
        if not 0 <= self.used_percent <= 100:
            raise ValueError("a usage window percentage must fall between 0 and 100")
        if (
            self.starts_at is not None
            and self.resets_at is not None
            and self.starts_at >= self.resets_at
        ):
            raise ValueError("a usage window must start before it resets")


@dataclass(frozen=True, slots=True)
class AgentUsage:
    """Everything one session's provider will say about what it has spent.

    An instance carrying neither a context window nor any usage window is legal and means the
    honest thing: this provider publishes nothing a reader can find. It is distinct from a
    reader returning `None`, which means the *session* could not be matched to a conversation
    at all — a difference the owner is entitled to, because the first is permanent and the
    second usually resolves itself on the agent's next turn.
    """

    context: ContextWindow | None = None
    windows: tuple[UsageWindow, ...] = ()
    observed_at: datetime | None = None
    stale_source: str | None = None
    """Where a figure came from when it did not come from the session's own files.

    Set by any reader that answered from somewhere other than the source it was asked of —
    Claude's limits, read out of the status-line hop's recording described in
    `adapters.agents.claude.usage`, and Codex's when its app server could not answer and the
    rollout file did. Presentation
    says so out loud, because a number whose freshness depends on a file rather than on the
    moment it was asked for must not be shown as though the service had just measured it.
    """

    awaits_screen: bool = False
    """The agent draws its figures on its screen, and none has been seen for this conversation.

    Not `None`, which says no conversation was matched, and not an empty answer, which says the
    agent publishes nothing: the figures come with a screen that draws them."""

    spend: SessionSpend | None = None
    """What the session used so far, or None for an agent that states none."""

    @property
    def is_empty(self) -> bool:
        """Whether this carries nothing worth rendering a line for."""
        return self.context is None and self.spend is None and not self.windows


class LimitsAbsence(Enum):
    """Why an agent published no rate-limit windows — three answers, never one blank.

    DEC-061's clause, made a type. An empty `windows` was already legal and already honest,
    but it was only ever *one* silence covering three different situations, and a surface
    reading it could say nothing more useful than nothing. The owner cannot act on a blank:
    "this agent never publishes limits" is permanent and fine, "no reading yet" may resolve
    on its own, and "unreadable" is a fault worth looking at. They must not render alike.

    Deliberately not a `str` subclass and deliberately not carrying its own wording: the
    *word* for each of these is presentation's to choose once (DEC-043), in
    `application.session_views`, so the two surfaces cannot drift into two vocabularies for
    one condition.
    """

    NOT_REPORTED = "not_reported"
    """The provider publishes nothing this project reads — `opencode`'s answer, and a complete
    one: nothing is pending and nothing is broken. `cursor-agent` answers it with
    `LimitsNote.OFF` while its switch is off, which is the one case where something would
    change it."""

    NO_READING = "no_reading"
    """The provider does publish limits, and none was found this time — no file yet, nothing
    matched, or the figure was past its freshness bound and discarded rather than shown."""

    UNREADABLE = "unreadable"
    """The read itself failed. The one absence that names a fault rather than a state, and
    the reason `registry.limits` files it: a reader that raised must not be indistinguishable
    from a provider that had nothing to say."""

    UNQUALIFIED = "unqualified"
    """A shape matched the document but no authorized measured sample has qualified it.

    Reported instead of windows, never beside them, so normal display, stop detection and lift
    decisions cannot treat an unmeasured shape as a reading. The explicit opt-in probe may still
    inspect the parsed shape separately."""


class LimitsNote(Enum):
    """What the owner can do about an absence, when the reader knows.

    An absence says why there are no windows; this says what would change that. A signal and
    not a sentence, for `LimitsAbsence`'s reason: the words are presentation's (DEC-043).
    """

    SIGN_IN = "sign_in"
    """The provider's own login is missing or was refused. This project never refreshes or
    writes another program's credential, so only the provider's CLI can mend it."""

    OFF = "off"
    """The read is one the owner has to switch on, and the switch is off. Beside
    `NOT_REPORTED` it separates "nothing to read without your say" from "nothing, ever"."""

    NO_KEY = "no_key"
    """No place the account's key may be kept holds one, so nothing was asked (DEC-200)."""

    KEY_REFUSED = "key_refused"
    """The provider refused the account's key. `AccountLimits.key_label` says where it is kept."""


@dataclass(frozen=True, slots=True)
class ResetGrant:
    """Remaining units of one type, with explicit handling for an unpublished expiry."""

    kind: str
    quantity: int
    expires_at: datetime | None
    expiry_known: bool
    usable: bool | None = None


@dataclass(frozen=True, slots=True)
class ResetInventory:
    """An account observation. A missing total means the source did not establish a count."""

    observed_at: datetime
    source: str
    total: int | None
    grants: tuple[ResetGrant, ...]
    complete: bool


@dataclass(frozen=True, slots=True)
class AgentLimits:
    """What one agent has spent against its plan, for the whole account rather than a session.

    Separate from `AgentUsage` because the two answer questions of different *scope*, and
    collapsing them is what the owner reported on 2026-08-29: a rate-limit window rendered
    inside a session's detail reads as that session's spend, when both providers that publish
    one publish it for the account. The window is the same fact whichever session is open, and
    a type that can only be obtained by naming a session cannot say so.

    That difference is also why this carries a `profile_id` and `AgentUsage` does not. A usage
    read is handed back to a caller that just named a session, so the identity is already in
    the caller's hand; a limits read takes no query at all, and a set of them would otherwise
    be a tuple of percentages with nothing to attach them to.

    **Nothing here is required and nothing is validated beyond `UsageWindow`'s own rules.**
    `opencode` and `cursor-agent` do not publish limits at all, so an empty `windows` is the
    honest answer rather than a degenerate one — and a type that refused it would push those
    readers into either returning `None`, which this project words as "no conversation
    matched" and means something else entirely, or inventing a window. DEC-061 forbids the
    second and the first would be a lie, so the empty tuple has to be legal.
    """

    profile_id: ProfileId
    windows: tuple[UsageWindow, ...] = ()

    _: KW_ONLY
    """Everything past here is *about* the answer rather than the answer, and is named.

    Measured during the stage that added `observed_at`: it was inserted between `windows` and
    `stale_source`, and one of the two callers still passing three positional arguments put the
    borrowed-cache string into the timestamp field and silently left the provenance stamp
    empty — so a figure this project cannot vouch for rendered as though it had been measured
    here, which is the one thing DEC-061 forbids outright. The payload stays positional because
    it is what the caller asked for; a field added between these two can no longer shift one
    into another.
    """

    observed_at: datetime | None = None
    """When the *provider* recorded these figures — not when this process read them.

    A rate-limit percentage only moves when the agent takes a turn, so the number in a file is
    a statement about the moment it was written and stays frozen while the agent is idle. The
    window it counts against keeps moving regardless. So a reading hours old is not a slightly
    old truth, and presentation is entitled to say how old it is; without this field the only
    honest alternatives would be to withhold the figure or to show it as current.

    `AgentUsage.observed_at` means the other thing — when the read happened — because a context
    window is re-derived from the transcript on every read and has no separate observation
    instant. The names match; the questions do not.
    """

    absence: LimitsAbsence | None = None
    """Why `windows` is empty, or `None` when it is not empty.

    The two are exclusive by construction and by test: a set of windows *is* the answer, so an
    absence beside it would be a contradiction on one row. Kept as a plain default rather than
    validated in `__post_init__` because the honest failure is a reader that forgot to say
    which silence it means, and that is a gap a contract test can name — where a raise here
    would take out the pane of a host whose provider merely changed its file format.
    """

    login: str | None = None
    """Whose login `LimitsNote.SIGN_IN` means, where it is not the agent's own account."""

    stale_source: str | None = None
    """Where these came from when they did not come from the provider's own accounting.

    Set for the reason `AgentUsage.stale_source` records, by whichever reader answered from a
    source other than the one it was asked of: Claude's, whose limits are read from the
    status-line hop's recording described in `adapters.agents.claude.usage` or, opt-in, from
    the usage API (`adapters.agents.claude.usage_api`), and Codex's, whose reader stamps the
    rollout file when the app server could not answer. A figure whose freshness
    depends on a file is never rendered as though the service had just measured it.
    """

    inventory: ResetInventory | None = None
    reports_reset_inventory: bool = False

    note: LimitsNote | None = None
    """What would mend `absence`, or `None` when the reader has nothing to add."""

    setting: str | None = None
    """The value of the provider's limits switch this answer was read under, where the reader
    is not on the switch's default; the row lists the others when the switch could fill it."""

    live: bool = False
    """Whether a rule may treat these figures as measured at `observed_at`.

    True only where the provider was asked at that instant *and* a decision admits the reading
    as evidence -- Cursor's usage API and Claude's, under DEC-118. False for a figure read out
    of a recording, whose stamp says when the recording was written and not when its figures
    were true: Claude's status line is redrawn with the limits a session cached from its last
    response, so the usage API's fallback to it is never live. A rule that needs "this was so at
    that instant" -- a limit stop lifting because its window fell clearly below full -- may take
    a live reading's word for it and no other's. Defaulted to the answer that claims nothing.
    """

    qualified: bool = True
    """Whether the live sample behind this shape was qualified.

    False only for a probe that matched a documented shape without an authorized measured
    sample (OD-10). Such a reading is never `live`, and the product router reports it as
    `LimitsAbsence.UNQUALIFIED` with no windows rather than exposing the unmeasured shape."""


@dataclass(frozen=True, slots=True)
class UsageQuery:
    """The identity of one managed session, in the terms a provider's files are searched by.

    None of the first four fields is optional-by-accident. `workspace` is what every provider keys
    its conversations on, `started_at` is what separates this session's conversation from the
    ones the owner ran in the same directory yesterday, and `resume_source_id` short-circuits
    both when it is present — a resumed session names its provider conversation exactly, so a
    reader that has one never has to search at all.
    """

    profile_id: ProfileId
    workspace: Path
    started_at: datetime
    resume_source_id: str | None = None
    session_id: str | None = None
    """The managed session's own id, for a reader that keeps a record per managed session.

    Claude's reader looks up the figure the status-line hop recorded under it (DEC-146). A
    query without one -- a reader set asked about no particular managed session -- reads the
    provider's files as before.
    """
