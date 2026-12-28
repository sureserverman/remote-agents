"""Value objects and row keys the app and its screens both need.

Extracted so `screens/` can import them without importing the app, which imports `screens/`
to install its default screen. Nothing here knows about Textual: these are the surface's own
data, and `app.py` re-exports them so existing importers keep working.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_views import selectable_area, session_lines, session_row
from remote_agents.domain.models import ProfileId, normalize_label
from remote_agents.domain.profiles import PermissionPreset

# Re-exported rather than re-implemented. Both of these used to be defined here *and* in
# `adapters/telegram/service.py`, byte for byte, which is how the two surfaces rendered both
# kinds of ORPHANED the same way (BL-031). They now live in `application/session_views.py`;
# the names stay importable from here because `screens/` and `app.py` take them from this
# module and there is nothing to gain from moving every import site.
__all__ = ["selectable_area", "session_lines", "session_row"]

# Row keys for choices that are navigation rather than data. The NUL prefix is what keeps
# them from colliding with a project id, a profile id, or a conversation reference.
# `_NEXT` and `_PREVIOUS` lived here until DEC-050 gave the local surface a scrolling
# history. No position on this surface pages any more; the bot still does, and its
# buttons are its own (DEC-043).
_BACK = "\x00back"
_CANCEL = "\x00cancel"
#: The one row a position shows in place of no rows at all. Disabled when rendered, so it
#: occupies the space the absent rows would have without becoming a choice.
_EMPTY = "\x00empty"


@dataclass(frozen=True, slots=True)
class LaunchSelection:
    """What the wizard has gathered so far, and nothing the surface has not been given.

    The optional permission override accompanies the project and agent. `label`, set by
    a launch-time step that no longer exists, is intentionally absent.
    A `review()` method went with it — three lines of gathered summary that no caller in `src/`
    or `tests/` ever read, because the breadcrumb took over naming the project and the agent
    and the one part it could not carry was the label.
    """

    project: CatalogProject | None = None
    profile: ProfileAvailability | None = None
    permissions: Mapping[ProfileId, PermissionPreset] = field(default_factory=dict)
    """What was picked for each agent for this launch: a pick for one never reaches another."""
    shown_permission: PermissionPreset | None = None
    """What the list said for `profile` when its row was pressed: that is what starts, though the
    default was changed on the other surface since. None where the list had nothing to say."""


@dataclass(frozen=True, slots=True)
class LaunchFailure:
    """A launch that handed back no session: what stays on screen, and what is said once.

    Two fields rather than one string because the two halves have different lifetimes, which
    is the distinction the status split is built on. `status` is what the owner may still need
    in a minute — an attach command they have to copy, or where to go next; `explanation` is
    why, which they read once and are done with.

    Returned rather than rendered for the reason `launch` has always returned its message: a
    failure has to leave the cursor somewhere deliberate, and only the screen that issued the
    launch knows where that is. That screen is the agent list now, and the indirection is what
    let the act move to it without this type changing at all.
    """

    status: str
    explanation: str


@dataclass(frozen=True, slots=True)
class AttachRequest:
    """The one command the app hands back to its caller after a ready launch."""

    session_id: str
    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.session_id or not self.argv:
            raise ValueError("an attach request needs a session and a command")

    @property
    def command(self) -> str:
        return " ".join(self.argv)


def label_or_error(value: str, limit: int) -> str | None:
    """Normalize an optional session label under the configured bound.

    The rule itself is `domain.models.normalize_label`; what this adds is the *optional* part.
    A blank field means "no label" on a form the owner may simply leave alone, so blank returns
    `None` here rather than raising — the one place the two differ, and the reason this wrapper
    exists at all instead of the screens calling the domain directly.
    """
    if not value.strip():
        return None
    try:
        return normalize_label(value, max_length=limit)
    except ValueError as error:
        # The domain states the rule; this surface states it in the words its form uses, and
        # the bound quoted is the host's configured one rather than the domain ceiling.
        raise ValueError(f"use a visible label of up to {limit} characters") from error
