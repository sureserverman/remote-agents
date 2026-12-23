"""Antigravity's provider vertical, and its descriptor."""

from __future__ import annotations

from pathlib import Path

from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import ProviderDescriptor


def descriptor(*, home: Path | None = None) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    Its screens, keys, hooks and files were measured on Antigravity CLI 1.6.3
    (`docs/acceptance-agy-screens.md` and the three beside it).
    """
    return ProviderDescriptor(
        ProfileId("agy"),
        # Told by its shape from the other agents' marks (DEC-010).
        glyph="🛸",
        name="Antigravity",
    )
