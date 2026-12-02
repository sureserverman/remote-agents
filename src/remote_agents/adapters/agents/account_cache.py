"""Invalidate in-memory account readings when the provider's login source changes."""

from hashlib import sha256
from pathlib import Path


def login_stamp(path: Path, environment_token: str | None = None) -> object:
    if environment_token:
        return sha256(environment_token.encode()).digest()
    try:
        stat = path.stat()
    except OSError:
        return None
    return path, stat.st_dev, stat.st_ino, stat.st_ctime_ns
