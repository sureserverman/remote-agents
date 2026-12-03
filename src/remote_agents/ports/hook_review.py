"""A snapshot shown on one session card and the result of the owner's answer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class HookReview:
    count: int
    identity: str


class HookAnswer(StrEnum):
    DECLINED = "declined"
    CHANGED = "changed"
    IDENTITY_UNAVAILABLE = "identity_unavailable"
    UNCERTAIN = "uncertain"
