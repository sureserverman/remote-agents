"""Invalidate in-memory account readings when the provider's login source changes."""

from hashlib import sha256
from pathlib import Path


def login_stamp(path: Path, environment_token: str | None = None) -> object:
    """Answer a value that changes whenever either login source changes.

    Both sources, not only the one assumed to be in use: with `OPENAI_API_KEY` set, a stamp of
    the variable alone missed a change to Codex's `auth.json` (a fresh `codex login`) until the
    memo ran out (release review, 2026-12-05). A change to the unused source costs one early
    re-read, which is cheap.
    """
    token = sha256(environment_token.encode()).digest() if environment_token else None
    try:
        stat = path.stat()
    except OSError:
        return token, None
    return token, (path, stat.st_dev, stat.st_ino, stat.st_ctime_ns)
