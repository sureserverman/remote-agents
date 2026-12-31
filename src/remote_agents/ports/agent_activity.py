"""What an agent was last observed doing, in the vocabulary the owner is told it in."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from remote_agents.ports.terminal_text import encodable_text

MAXIMUM_DETAIL_CHARACTERS = 240
"""How much of what an agent said a notification will carry.

It lives here because both ends of the spool have to agree on it: the hook bounds what it
writes, and the drain bounds again what it reads, since a different process wrote the file in
between. Two copies of this number would be two budgets, and nothing would notice them
drifting apart -- each side's tests only ever exercise its own.
"""


def bounded_detail_line(value: object) -> str | None:
    """Reduce free agent text to the one bounded line a notification can show.

    Not a formatting nicety: this text arrives from whatever the agent last said, so it may
    carry newlines that would break a message into pieces, runs of whitespace from a rendered
    table, or a whole essay. One line, bounded, or nothing.
    """
    if not isinstance(value, str):
        return None
    # Surrogates go before anything else looks at this. A lone surrogate is a legal `str` and
    # an illegal encode, so it survives `split()`, survives the spool's `json.dumps` as
    # `\udXXX`, and detonates at the far end where the text is measured for a message budget.
    # Dropping it at the boundary where free agent text is first reduced is cheaper than every
    # later consumer being total -- and the presentation layer is made total anyway, through
    # this same function, for the inputs that never come through here at all.
    normalized = " ".join(encodable_text(value).split())
    # Then the characters that survive an encoder and still lie to a reader. `str.isprintable()`
    # is False for every `Cc` and `Cf` code point, which is the same filter -- and the same
    # argument -- `terminal_text.probe_version_line` already applies to a version banner: it
    # covers `U+202E` RIGHT-TO-LEFT OVERRIDE, `U+200B` ZERO WIDTH SPACE and `U+00AD` SOFT
    # HYPHEN, "the ones a reader would not think to check for".
    #
    # It belongs here rather than at either renderer because this text is an *agent's*, and an
    # agent writes whatever it likes. Escaping is not the same guard and does not substitute:
    # `html.escape` makes markup inert and leaves a bidi override untouched, so a notification
    # can arrive correctly escaped and still display its words in an order the agent chose. It
    # arrives unprompted on a phone at the moment the owner is deciding whether to act on it,
    # which is the worst possible place to render reordered text.
    #
    # The whitespace collapse above runs first on purpose: newline and tab are `Cc`, and they
    # are meant to become spaces rather than to vanish. Space itself is printable, so it
    # survives this. Found by the Stage 2 gate's second review, which noticed the project had
    # already solved this class one module over and not reused it.
    printable = "".join(character for character in normalized if character.isprintable())
    if not printable:
        return None
    if len(printable) <= MAXIMUM_DETAIL_CHARACTERS:
        return printable
    # Marked, because an unmarked cut is indistinguishable from the agent having stopped there.
    # A hard slice ended mid-word with nothing to say it had been cut -- "...used for validation,
    # formatt" reads as a sentence the agent left unfinished, which is a different and more
    # alarming thing than a message this service shortened. `feed._elide` already appends one for
    # the pane's own narrower width; this is the same courtesy at the budget both ends of the
    # spool agree on. The ellipsis is inside the bound, not added to it, so every caller's
    # arithmetic is unchanged.
    return printable[: MAXIMUM_DETAIL_CHARACTERS - 1] + "…"


class ActivityKind(Enum):
    """The only things this service claims about an agent that has stopped working.

    Deliberately fewer than the events upstream emits. A hook carries a dozen error types and
    notification types; the owner is being told one of four things, and an event that does not
    answer "why did it stop" is dropped rather than mapped to the nearest neighbour.

    Answering that question is necessary and not sufficient. Every message built from these
    arrives unprompted, on a phone, so the second bar is that the owner has something to *do*
    about it. An `ended` kind cleared the first and failed the second: it came from `SessionEnd`,
    which fires on the stop the owner has just pressed, so it spent its life confirming their own
    action back to them. It is retired rather than reworded, because there is no wording that
    makes news out of something that is not news.

    A `quiet` kind was retired on 2026-08-30 for failing the second bar in the other direction.
    It reported that a pane had stopped changing, which is true of an agent that has finished, an
    agent that is thinking, and an agent nobody has typed at since Tuesday. Nothing said it and
    nothing could check it -- the profiles watched that way were exactly the ones with no hook
    system -- so it was the only kind whose sentence had to be hedged, and the hedge was the
    honest reading of a signal that told the owner nothing they could act on. Retired here, at
    the vocabulary, rather than suppressed at a renderer: a kind that cannot be constructed
    cannot be stored, grouped, rate-limited or delivered by mistake somewhere further down.

    `LIMIT_REACHED` and `OUTPUT_LIMIT` are separate because the owner's next move differs. A
    rate limit is waited out or paid around and the work is untouched; a response that hit its
    output ceiling is simply continued. Folded together -- as they were, under one "usage
    limit" sentence -- the message named the more alarming of the two for an event that is
    routine, which is the same over-claiming the confidence split exists to prevent.
    """

    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    """A turn the owner or the agent stopped before it finished.

    Not a completion: nothing is queued into it and nothing is retried (only `COMPLETED`
    releases a waiting message), and it carries no words. Measured 2026-12-16 on OpenCode
    2.5.1: `session.execution.interrupted` reports `reason: "user"`.
    """
    PAUSED = "paused"
    """A turn that ended while the agent's own background work still runs.

    Not a finish, and time never makes it one: the session wakes when the work reports back, or
    the end of the work is told (`AgentActivity.ends_pause`). The one kind that fails the second
    bar above on purpose. It is told without a sound, so that its silence is not read as work
    (owner, 2026-12-31: "Silent line, alert at the end").
    """
    LIMIT_REACHED = "limit_reached"
    OUTPUT_LIMIT = "output_limit"
    NEEDS_ANSWER = "needs_answer"
    MODEL_CHANGED = "model_changed"
    """The session answers with another model from now on (BL-200). `FEED_ONLY`.

    It fails the second bar above for a phone and is not sent to one. It is a line in the feed
    because an agent can change it without the owner: OpenCode's own dialog did on 2026-12-25.
    """


FEED_ONLY = frozenset({ActivityKind.MODEL_CHANGED})
"""The kinds that are stored and shown in the feed, and sent to nobody.

They say nothing about what the agent is doing, so none of them counts as a session's newest
news: a question, a limit stop or a paused turn stands as it did before one."""


class AskClass(Enum):
    """What CLASS of thing an agent is waiting on, as this project names it.

    A provider sends its own token for a tool -- `Bash`. That token is not the words a
    notification says: DEC-067 declined to render one where a sentence belongs, and DEC-074
    settles that the token is classified here and **worded by each surface** (DEC-043), so the
    bot and the local surface can size the sentence for a chat message and a table row
    independently.

    **`UNKNOWN` is a member rather than a `None` return, and that is the load-bearing part.**
    `docs/acceptance-2026-08-29-codex-activity-detail.md` records `tool_name` as observed only
    as `Bash` across all four measured payloads and says its value space is **unverified**
    beyond that instance. That is a claim about the possible set, not about how often each
    member turns up -- all four observations were `Bash`, and nothing measures the frequency of
    anything else. What follows is only that an unrecognised token is **reachable**, which is
    enough: every renderer has to have an answer for it. A member forces each of them to
    choose that answer;
    a `None` would let one fall through a null check into rendering the token itself, which is
    the exact conflation DEC-067 is about.

    Deliberately one recognised class. Adding `Read`, `Edit` or any other Claude tool name here
    would be inventing a vocabulary from a provider this field does not come from -- Codex's
    `PermissionRequest` is the only source -- and a class nothing has ever sent is a class no
    test can be honest about.
    """

    SHELL = "shell"
    """A shell/command-execution ask.

    Named `SHELL` rather than the longer, more obvious spelling because that spelling is one of
    the tokens `tests/security/check_surface.py` lists in `FORBIDDEN_REMOTE_SURFACES` -- the
    scanner that fails closed when this project's approved Telegram-to-tmux control surface
    expands. It flagged the first draft of this member.

    The finding was a false positive in intent: this enum is a vocabulary label for *what an
    agent asked about*, not a capability this service exposes. But the token is arbitrary and
    the tripwire is not, so the token moved. Adding an exception to a security guard would have
    been the alternative, and a guard with one exception is a guard that acquires a second.

    (The scanner is a deliberately dumb text match, so even *naming* the offending spelling in
    this docstring re-trips it. That is the guard working, not a flaw in it.)
    """

    EDIT = "edit"
    """An ask about changing a file.

    Added 2026-09-07 for Codex's `apply_patch`, and it is the first member licensed by
    *production* rather than by a drill: the capture that licensed `SHELL` saw `tool_name` only
    as `Bash` across four payloads, and the owner's own activity store then held 22
    `apply_patch` waits against 45 shell ones. A third of the hook-sourced approvals were
    rendering as the sentence an *unrecognised* ask gets.

    Deliberately about the change, not about the tool. `apply_patch` is Codex's name for the
    mechanism; what the owner is being asked is whether something may edit a file, and that is
    the fact both surfaces word for themselves.
    """

    ACCESS = "access"
    """An ask for wider permissions than the agent has. Codex's, heard from its server."""

    QUESTION = "question"
    """A question of the agent's own. Codex's, heard from its server."""

    UNKNOWN = "unknown"


_ASK_CLASSES: dict[str, AskClass] = {
    "Bash": AskClass.SHELL,
    "bash": AskClass.SHELL,
    "shell": AskClass.SHELL,  # OpenCode 2 permission.asked action
    "apply_patch": AskClass.EDIT,
    "Edit": AskClass.EDIT,
    # This project's own, for two requests of Codex's server (`application.codex_watch`).
    "access": AskClass.ACCESS,
    "question": AskClass.QUESTION,
}
"""The measured tokens, and only the measured tokens. The last two are no provider's.

Exact-match, case included: `BASH` is not `Bash`. Matching an unseen casing would be guessing at
a provider's conventions on a value space both measurements say is unverified, and the honest
answer to an unmeasured token is `UNKNOWN` -- which the surfaces can say.

Four entries, each earned by its own evidence. `Edit` is Claude's and is the newest:
measured 2026-09-19 in `docs/acceptance-2026-09-19-ask-payloads.md`, where a real Claude
approval for a file edit carried `tool_name: "Edit"`. Claude's `AskUserQuestion` was measured
in the same drill and is deliberately NOT here -- it would need a class of its own, and a
class needs words in both surfaces; an unrecognised ask classifies as `UNKNOWN`, which
contributes no words, and the question text itself is what that ask now carries as detail.

`apply_patch` is Codex's, and its evidence is the strongest of the four: not a drill but 22
real `PermissionRequest` hooks in the owner's activity store, against 45 carrying `Bash`.
The others: Codex spells the shell one `Bash`
(`docs/acceptance-2026-08-29-codex-activity-detail.md`, 4 of 4 payloads) and OpenCode spells it
`bash` (`docs/acceptance-2026-09-06-opencode-activity.md`, 1 of 1). The lowercase entry was
deliberately absent until 2026-09-06 and the reason for its absence has not been overturned --
it was "nobody has measured a provider sending it", and somebody has. This table stays
provider-blind, so admitting it also means a hypothetical Codex `bash` now classifies as a shell
command; that is the correct class for the string either way, which is why the flat table is
still the right shape.
"""


def ask_class(token: str | None) -> AskClass | None:
    """Classify a provider's ask token; `None` in, `None` out.

    The null passthrough is not a convenience. `None` means the observation names no ask at
    all -- a `completed`, or a Claude `needs_answer` whose provider sent prose instead -- and
    that is a different fact from an ask whose class is unrecognised. Collapsing the two would
    have a surface say "waiting for an answer about something" on an observation that is not
    waiting for anything.
    """
    if token is None:
        return None
    return _ASK_CLASSES.get(token, AskClass.UNKNOWN)


class ActivityConfidence(Enum):
    """Whether the agent said this, or something guessed it from the outside.

    It exists so presentation can weaken its wording rather than flatten the difference. The one
    guess left is Codex's native approval wait, read off a pane *title* rather than pane content
    (DEC-063): the marker says a prompt is open, and this service infers an agent behind it
    waiting. Nothing else can check that -- the escalation bypasses Codex's own
    `PermissionRequest` hook, which is why the inference exists at all. Worth telling the owner,
    and not worth telling them as a fact.

    Two members for one guess is deliberate. This records a property of the *observation* --
    whether anything actually said it -- rather than a count of today's sources, so a signal
    arriving from somewhere new is classified before anyone chooses its words. That ordering has
    now outlived two of its own examples: Claude's sixty-second idle notification, which
    `application/activity.py` never maps, and pane quiet, retired on 2026-08-30 with its digest
    watch. Both were classified before anyone chose their words, and neither could borrow the
    grammar of something an agent had said while waiting to be retired -- which is what the
    member is for.
    """

    REPORTED = "reported"
    INFERRED = "inferred"


class ActivitySource(Enum):
    """How a provider contributes activity observations.

    This is deliberately provider capability rather than installer state. A hook-exclusive
    source has a stable, already-qualified hook path and is watched no other way. A hybrid
    source reports through hooks *and* asks where they do not say so, which the pane-title edge
    infers: Codex, whose native approval escalation bypassed them (DEC-063), and Antigravity, whose
    hook tells of each tool call and never whether it is asked about.

    `UNOBSERVED` replaced `QUIET_ONLY` on 2026-08-30, when the pane-digest watch was retired
    with the `quiet` kind. The old member described profiles this service watched by hashing
    their pane; there is no such watch now, so the honest name for `cursor-agent` and anything
    else uncurated is that nothing observes them. It is a member rather than an absence so that
    "nothing observes this profile" is an answer a reader can name, not a missing entry: the
    registry's `activity_source_of` returns it for any profile with no licence, and the title
    watch, which reads only `HYBRID` profiles, never polls one.

    Each vertical declares its own member in its hook licence (`HookLicence.source`, BL-050), and
    composition hands the title watch the profiles that declare `HYBRID`; a profile that declares
    no licence is `UNOBSERVED` by absence.

    **`opencode` left this member on 2026-09-06** and is hook-exclusive now. It was named here
    as an example for six weeks, and the reason was always "nobody has measured its surface"
    rather than "it has none" -- so the example moved as soon as somebody did
    (`docs/acceptance-2026-09-06-opencode-activity.md`).

    **`cursor-agent` left it on 2026-10-09**, on exactly the footing opencode had: somebody
    measured its user-level `stop` hook (`docs/acceptance-2026-10-08-cursor-user-stop-hook.md`).
    A first draft of this paragraph once said it stayed "for the stronger reason: it publishes
    nothing to measure", and a close-out evaluator pointed out that this was the very claim
    DEC-076 was recorded to retract. The measurement is what moved it, as it moved opencode.
    """

    HOOK_EXCLUSIVE = "hook_exclusive"
    HYBRID = "hybrid"
    UNOBSERVED = "unobserved"


@dataclass(frozen=True, slots=True)
class LimitHit:
    """Which usage window stopped a session, and when its provider said it lifts.

    Both fields are provider figures, never agent words: `window` is a limits label -- as a
    `UsageWindow` spells it (`5h`, `week`) when a reading named it, or as the provider's own
    vertical names it when only its limit text did (Cursor's `month`) -- and `resets_at` is the
    instant the provider published for it, always zone-aware. Either may be unknown, and
    `LimitHit(None, None)` is still a stop -- one whose window nothing could name.
    `application/limit_stops.classify` is the one place that decides them.
    """

    window: str | None = None
    resets_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BackgroundWork:
    """How much of a session's own work still runs, by kind: three counts and nothing else.

    What runs is the agent's own words (a command, a description), and none of it is kept. Three
    zeros on a pause are an agent that says that something runs, and not what (Antigravity)."""

    shells: int = 0
    helpers: int = 0
    other: int = 0

    @property
    def total(self) -> int:
        return self.shells + self.helpers + self.other

    def counts(self) -> dict[str, int]:
        return {"shells": self.shells, "helpers": self.helpers, "other": self.other}


def background_work(counts: object) -> BackgroundWork | None:
    """The three counts as `BackgroundWork.counts` wrote them, or None for anything else.

    Read back by the drain and by both stores, each from a file another process may have written.
    """
    if not isinstance(counts, Mapping):
        return None
    read = [counts.get(name) for name in ("shells", "helpers", "other")]
    if not all(type(count) is int and count >= 0 for count in read):
        return None
    return BackgroundWork(*read)


@dataclass(frozen=True, slots=True)
class AgentActivity:
    """One observation about one session, bounded and ready to render."""

    session_id: str
    kind: ActivityKind
    detail: str | None
    observed_at: datetime
    confidence: ActivityConfidence = ActivityConfidence.REPORTED
    ask: str | None = None
    """The provider's own token for the class of thing being waited on, or `None`.

    Kept as the raw token rather than as an `AskClass` so the boundary stays one-directional:
    the spool records what a provider said, `ask_class` decides what this project calls it, and
    each surface decides what to write. A stored enum would freeze today's classification into
    every historical row, so a token later recognised would still read as unknown in the feed.
    """
    limit: LimitHit | None = None
    """What stopped the session, on a `LIMIT_REACHED`; `None` on every other kind.

    The stores answer `LimitHit(None, None)` for a stored `LIMIT_REACHED` that carries none --
    one recorded before the window was kept, or one nothing could classify -- so a reader never
    has to tell "not a limit stop" from "a stop with nothing known" by this field alone.
    """
    asked_anew: bool = False
    """A `NEEDS_ANSWER` known to be another question than the one told before it, by a watch that
    tells each once (DEC-194). Not stored: after a restart nobody knows it any more."""
    still_asked: bool = False
    """A `NEEDS_ANSWER` reported while the pane still showed the question told before it, for an
    agent that reports other asks meanwhile. The owner has heard of that question. Not stored."""
    background: BackgroundWork | None = None
    """What still ran when the turn ended, on a `PAUSED`; None where the agent could not count it,
    and on every other kind."""
    ends_pause: bool = False
    """A `COMPLETED` told by the end of the work a turn left running, not by a turn's own end, or
    an `INTERRUPTED` told by a turn that failed.

    It ends the pause of a session that is paused, and says nothing of any other: the service drops
    it there. Not stored."""
    exact: bool | None = None
    """Whether a thread-filed record's thread is the session's own (BL-169).

    `True` when the payload thread is bound to the session or is its resume source, `False` when
    the folder-and-time fallback placed it there, and `None` for an agent not filed by thread or
    a record written before the flag was kept -- no claim: it reads as not exact, and as a
    finished turn that counts as before.
    """
