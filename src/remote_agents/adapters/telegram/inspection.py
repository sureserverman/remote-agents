"""Read-only, bounded terminal-output presentation for Telegram."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

from remote_agents.adapters.telegram.labels import marked
from remote_agents.application.captures import render_capture
from remote_agents.application.last_answer import LAST_ANSWER_LABEL, ShownAnswer


@dataclass(frozen=True, slots=True)
class InspectionResult:
    kind: str
    text: str
    attachment: bytes | None
    filename: str | None
    redacted: bool
    truncated: bool


#: What may stand above the text: a session's number and its folder's name, and one line more.
HEADING_UNITS = 400

#: The most of a screen, or of an answer, that is sent.
MAX_LINES = 500
MAX_BYTES = 128 * 1024

_CUT = "The beginning of this answer is cut."


def inspection_text(about: str, result: InspectionResult) -> str:
    """`📄 <b>Inspect</b> · #7 remote-agents` over the capture, or over why there is none."""
    return _headed("session.inspect", "Inspect", about, _shown(result))


def answer_text(about: str, result: InspectionResult | str, *, lead: str = "") -> str:
    """`💬 <b>Last answer</b> · #7 remote-agents` over the answer, or over a sentence instead."""
    if isinstance(result, str):
        return _headed("session.answer", LAST_ANSWER_LABEL, about, escape(result))
    shown = f"{escape(lead)}\n{_shown(result)}" if lead else _shown(result)
    return _headed("session.answer", LAST_ANSWER_LABEL, about, shown)


def _headed(action: str, title: str, about: str, shown: str) -> str:
    heading = marked(action, f"<b>{title}</b>") + (f" · {escape(about)}" if about else "")
    return f"{heading}\n{shown}"


def _shown(result: InspectionResult) -> str:
    shown = escape(result.text)
    return f"<pre>{shown}</pre>" if result.kind == "text" else shown


def _fits(text: str, telegram_limit: int) -> bool:
    """As it is sent: `<` is four characters there, and a quote is six."""
    return len(escape(text).encode("utf-16-le")) // 2 <= telegram_limit


def answer_capture(answer: ShownAnswer, *, telegram_limit: int) -> InspectionResult:
    """An answer as Inspect sends a screen: in the message, or attached where it does not fit."""
    text = f"[{_CUT}]\n{answer.text}" if answer.truncated else answer.text
    redacted = "[REDACTED]" in text
    if _fits(text, telegram_limit):
        return InspectionResult("text", text, None, None, redacted, answer.truncated)
    said = "The answer is attached as UTF-8 text." + (f" {_CUT}" if answer.truncated else "")
    return InspectionResult(
        "attachment", said, text.encode(), "last-answer.txt", redacted, answer.truncated
    )


def inspect_capture(
    raw: bytes,
    *,
    redactions: tuple[str, ...] = (),
    telegram_limit: int = 4096,
) -> InspectionResult:
    """Present safe captured output without accepting or sending agent input."""

    if telegram_limit < 1:
        raise ValueError("Telegram text limit must be positive")
    rendered = render_capture(raw, max_lines=MAX_LINES, max_bytes=MAX_BYTES, redactions=redactions)
    if rendered.text is None:
        return InspectionResult(
            "refused", "binary output cannot be displayed.", None, None, False, False
        )
    text = rendered.text
    truncated = rendered.truncated
    redacted = "[REDACTED]" in text
    inline_text = text + ("\n[output truncated]" if truncated else "")
    if _fits(inline_text, telegram_limit):
        return InspectionResult(
            "text",
            inline_text,
            None,
            None,
            redacted,
            truncated,
        )
    return InspectionResult(
        "attachment",
        "Output is attached as UTF-8 text." + (" Output was truncated." if truncated else ""),
        text.encode(),
        "session-output.txt",
        redacted,
        truncated,
    )
