"""Which position the local terminal surface is currently showing.

Every position is a `Screen` that declares its own `position`, so this is a one-line read.
It stays a shared helper rather than being inlined because it is the single place tests ask
"where is the surface", and asserting on the *name* rather than on a class keeps the
committed snapshot baselines and these assertions speaking the same vocabulary.
"""

from __future__ import annotations

import asyncio

from textual import events


def position(app) -> str:
    """The name of the position on screen."""
    return app.screen.position


async def until_asked(app) -> None:
    """Wait for the force question, before any `pilot.pause()` or `pilot.press()`.

    The handler that asks waits for the answer. A pilot that looks just before the question is
    drawn waits for the screen beneath, which cannot reply until then, and fails after 30 seconds.
    """
    async with asyncio.timeout(10):
        while getattr(app.screen, "position", "") != "FORCE_MODAL":
            await asyncio.sleep(0.01)


async def press_until_asked(app, key: str) -> None:
    """Hand the key over as the terminal's driver does, which waits for nothing."""
    app.post_message(events.Key(key, key if len(key) == 1 else None))
    await until_asked(app)
