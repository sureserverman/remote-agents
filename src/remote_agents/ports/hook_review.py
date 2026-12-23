"""A snapshot shown on one session card and the result of the owner's answer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class HookReview:
    count: int
    identity: str


class HookAnswer(StrEnum):
    TRUSTED = "trusted"
    TRUSTED_OTHER = "trusted_other"
    """Codex trusted and continued, but still lists the card's set: the files changed."""
    DECLINED = "declined"
    CHANGED = "changed"
    UNCERTAIN = "uncertain"


class HookState(StrEnum):
    """What a provider's settings hold of the hooks this project installs there."""

    INSTALLED = "installed"
    MISSING = "missing"
    STALE = "stale"
    EDITED = "changed by hand"
    UNREADABLE = "unreadable"
