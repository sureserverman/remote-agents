"""Pi's provider vertical, and its descriptor."""

from __future__ import annotations

from pathlib import Path

from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import ProviderDescriptor


def descriptor(*, home: Path | None = None) -> ProviderDescriptor:
    """This provider's declared capability set (ARCH-04).

    Its screens, keys and files were measured on Pi 0.85.1 (`docs/acceptance-pi-screens.md`,
    `docs/acceptance-pi-events.md`).
    """
    return ProviderDescriptor(
        ProfileId("pi"),
        # Told by its shape from the star, the two diamonds and the triangle (DEC-010), and not a
        # plain circle, which is what every status mark is.
        glyph="🥧",
        name="Pi",
    )
