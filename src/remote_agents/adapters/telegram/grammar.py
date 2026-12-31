"""The shapes every message of this bot has: a notification, a result, a pending line, a refusal.

A screen composes its own title and body. What is here is what more than one sender draws, so that
the headline, the subject line and the words of an old button are written once.
"""

from __future__ import annotations

import re
from html import escape

from remote_agents.adapters.telegram.labels import AgentIcons
from remote_agents.application.session_views import session_generation
from remote_agents.domain.models import SessionRecord


class Html(str):
    """Text that is markup already: `notice_line` escapes any other string."""

    __slots__ = ()


STALE = Html("↻ <b>That button was out of date.</b> This is the screen as it is now.")
"""What a press on an old button is told, whatever it would have done. The screen follows."""

SESSION_ENDED = Html("⚠️ <b>That session has ended.</b>")


def subject(icons: AgentIcons, record: SessionRecord) -> Html:
    """`✳️ #7 remote-agents`: a session as a notification or a result names it, as markup.

    A pane not yet verified to run its agent says so here too (DEC-177)."""
    generation = session_generation(record)
    unverified = f" ({escape(generation)})" if generation else ""
    return Html(
        f"{icons.text(record.profile_id)}#{record.display.sequence} "
        f"{escape(record.display.project_slug)}{unverified}"
    )


def notice(mark: str, headline: str, *body: str, age: str | None = None) -> str:
    """A notification: `{mark} <b>What happened</b> · 4m`, then its lines, each as markup.

    The headline is plain words. A line that is empty is left out."""
    head = f"{mark} <b>{escape(headline)}</b>" + (f" · {escape(age)}" if age else "")
    return "\n".join((head, *(line for line in body if line)))


def result(
    verb: str, about: str = "", *, worked: bool = True, mark: str | None = None, why: str = ""
) -> Html:
    """A result: `✅ <b>Stopped</b> · {about}`, and under it why, then what to do next.

    `verb` and `why` are plain words, `about` is markup."""
    lead = mark or ("✅" if worked else "⚠️")
    line = f"{lead} <b>{escape(verb)}</b>" + (f" · {about}" if about else "")
    return Html(line + (f"\n{escape(why)}" if why else ""))


def refused(words: str) -> Html:
    """A refusal that is only a sentence: `⚠️ <b>No projects found.</b> Try another name.`

    `words` are plain, and the first sentence is the bold one. No words are no line."""
    if not words:
        return Html("")
    first, *rest = re.split(r"(?<=[.?!]) (?=[A-Z])", words, maxsplit=1)
    lead = f"⚠️ <b>{escape(first)}</b>"
    return Html(f"{lead} {escape(rest[0])}" if rest else lead)


def pending(doing: str, waits_for: str) -> Html:
    """`⏳ <b>Stopping #7</b> · waiting for the agent to exit`."""
    return Html(f"⏳ <b>{escape(doing)}</b> · {escape(waits_for)}")


def expandable(text: str) -> str:
    """The agent's own words, as markup from plain text."""
    return f"<blockquote expandable>{escape(text)}</blockquote>"
