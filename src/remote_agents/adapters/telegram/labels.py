"""Button labels: the one table of marks and colours, and the agents' icons.

The shared words (`ACTION_LABELS`, `ROLLOVER_ACTION_LABELS`, `PERMISSION_LABELS` and the rest) are
drawn as they are; the mark in front of one is this surface's. Telegram has no separator, so shape
plus a glyph is what tells a stop from a read on a keyboard.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from html import escape

from remote_agents.adapters.telegram.presenters import Button
from remote_agents.application.session_actions import ACTION_LABELS, CLEANUP, FORCE, GRACEFUL


@dataclass(frozen=True, slots=True)
class Mark:
    glyph: str
    style: str | None = None
    """The button's colour. A second signal, never the only one (DEC-010): the glyph and the words
    say the same on a client that draws none."""
    trailing: bool = False
    """Drawn after the words: `Next ›`."""


#: `success` says yes, `danger` cannot be undone, `primary` is the one way forward.
MARKS: dict[str, Mark] = {
    # Navigation
    "back": Mark("\u2039"),  # ‹
    "prev": Mark("\u2039"),
    "next": Mark("\u203a", trailing=True),  # ›
    "projects.newer": Mark("\u2039"),
    "projects.older": Mark("\u203a", trailing=True),
    "session.more": Mark("\u22ef"),  # ⋯
    "open": Mark("\u2197"),  # ↗
    "refresh": Mark("\u21bb"),  # ↻
    "again": Mark("\u21bb"),
    "sessions": Mark("\U0001f5c2\ufe0f"),  # 🗂️
    "limits": Mark("\U0001f4ca"),  # 📊
    "projects": Mark("\U0001f4c1"),  # 📁
    "settings": Mark("\u2699\ufe0f"),  # ⚙️
    # A session
    "session.message": Mark("\u2709\ufe0f"),  # ✉️
    "session.interrupt": Mark("\u270b"),  # ✋
    "session.interrupt_all": Mark("\u270b"),
    "session.inspect": Mark("\U0001f4c4"),  # 📄
    "session.answer": Mark("\U0001f4ac"),  # 💬
    "session.attach": Mark("\U0001f4ce"),  # 📎
    "session.rename": Mark("\u270f\ufe0f"),  # ✏️
    "session.permissions": Mark("\U0001f6e1\ufe0f"),  # 🛡️
    "remote.control": Mark("\U0001f4e1"),  # 📡
    "session.compact": Mark("\U0001f5dc\ufe0f"),  # 🗜️
    "session.rollover": Mark("\U0001f501"),  # 🔁
    "session.rollover.note": Mark("\U0001f4dd"),  # 📝
    "session.rollover.cancel": Mark("\u2715"),  # ✕
    "session.rollover.retry": Mark("\u21bb"),
    "session.fresh": Mark("\U0001f195"),  # 🆕
    "session.fresh.finish": Mark("\u2705"),  # ✅
    "session.reconnect": Mark("\U0001f50c"),  # 🔌
    GRACEFUL: Mark("\u23f9\ufe0f"),  # ⏹️
    CLEANUP: Mark("\U0001f9f9"),  # 🧹
    FORCE: Mark("\u26d4", "danger"),  # ⛔
    "session.unqueue": Mark("\u2715"),
    "session.queue.cancel": Mark("\u2715"),
    "session.queue.replace": Mark("\u270f\ufe0f"),
    # Answers
    "session.ask.once": Mark("\u2705", "success"),
    "session.ask.always": Mark("\u267e\ufe0f"),  # ♾️
    "session.ask.reject": Mark("\U0001f6ab"),  # 🚫
    "session.trust": Mark("\u2705", "success"),
    "session.decline": Mark("\U0001f6ab"),
    "session.hooks.trust": Mark("\u2705", "success"),
    "session.hooks.decline": Mark("\U0001f6ab"),
    "session.form.open": Mark("\u2753"),  # ❓
    "session.form.type": Mark("\u2328\ufe0f"),  # ⌨️
    "session.form.review": Mark("\U0001f4cb"),  # 📋
    "session.form.submit": Mark("\u2705", "primary"),
    "session.form.dismiss": Mark("\u2715"),
    # Projects and schedules
    "projects.show": Mark("\U0001f4c1"),
    "projects.search": Mark("\U0001f50e"),  # 🔎
    "project.open": Mark("\u2795"),  # ➕
    "launch.agents": Mark("\u2795", "primary"),
    "launch.permissions": Mark("\U0001f6e1\ufe0f"),
    "folder.shared": Mark("\U0001f4c1"),
    "folder.worktree": Mark("\U0001f33f"),  # 🌿
    "schedule": Mark("\u23f0"),  # ⏰
    "schedules.pause": Mark("\u23f8\ufe0f"),  # ⏸️
    "schedules.resume": Mark("\u25b6\ufe0f"),  # ▶️
    "schedules.deleted": Mark("\U0001f5d1\ufe0f"),  # 🗑️
    "schedule.time": Mark("\u2328\ufe0f"),
    "sched.confirm": Mark("\u2705", "success"),
    "schedule.message": Mark("\u270f\ufe0f"),
    "sched.days": Mark("\u2705"),
    # Settings: a section's mark leads its title, its button and each of its rows
    "settings.remote": Mark("\U0001f4e1"),
    "settings.permissions": Mark("\U0001f6e1\ufe0f"),
    "settings.model": Mark("\U0001f9e0"),  # 🧠
    "settings.limits": Mark("\U0001f4ca"),
    "settings.recovery": Mark("\u267b\ufe0f"),  # ♻️
    "copy": Mark("\U0001f4cb"),
    # Typed steps
    "entry.cancel": Mark("\u2715"),
    "entry.resume": Mark("\u21a9\ufe0f"),  # ↩️
}
"""Every button this bot draws, by its action or, where one action serves several buttons, by a
name of its own. `docs` of the redesign: one mark for each action, and no button without one but an
option the agent wrote."""

_GLYPHS = frozenset(mark.glyph for mark in MARKS.values())


def marked(action: str, label: str) -> str:
    """`⏹️ Stop and close`, or `Next ›` where the mark trails."""
    mark = MARKS[action]
    return f"{label} {mark.glyph}" if mark.trailing else f"{mark.glyph} {label}"


def button(action: str, label: str, callback: str, *, style: str | None = None) -> Button:
    """The button of one action, in its mark and colour."""
    return Button(marked(action, label), callback, style=style or MARKS[action].style)


def action_button_label(action: str) -> str:
    """`⏹️ Stop and close` -- the shared label behind this surface's mark."""
    return marked(action, ACTION_LABELS[action])


def unmarked(label: str) -> str:
    """Recover the words of a button this surface marked, for anything decoding one.

    The inverse of `marked`, and safe on a label that carries none: a mark is exactly one token at
    one end, and no shared label begins or ends with one.
    """
    head, separator, rest = label.partition(" ")
    if separator and head in _GLYPHS:
        return rest
    rest, separator, tail = label.rpartition(" ")
    return rest if separator and tail in _GLYPHS else label


@dataclass(frozen=True, slots=True)
class AgentIcons:
    """Each agent's icon: its declared glyph, or a custom emoji where the owner configured one.

    Telegram draws a custom emoji of a bot only under conditions of its own (Premium on the owner's
    account, or a username bought for the bot), so the glyph is the default and stays the fallback
    text inside the tag.
    """

    glyphs: Mapping[str, str] = field(default_factory=dict)
    emoji: Mapping[str, str] = field(default_factory=dict)

    def text(self, profile_id: object) -> str:
        """The icon and a space, as message HTML; nothing for a profile that declares none."""
        glyph = escape(self.glyphs.get(str(profile_id), ""))
        if not glyph:
            return ""
        emoji = self.emoji.get(str(profile_id))
        if emoji is None:
            return f"{glyph} "
        return f'<tg-emoji emoji-id="{escape(emoji)}">{glyph}</tg-emoji> '

    def button(self, profile_id: object, label: str, callback: str) -> Button:
        """A button led by the agent's icon. A custom emoji is a field of its own, not a word."""
        emoji = self.emoji.get(str(profile_id))
        if emoji is not None:
            return Button(label, callback, icon=emoji)
        glyph = self.glyphs.get(str(profile_id), "")
        return Button(f"{glyph} {label}" if glyph else label, callback)
