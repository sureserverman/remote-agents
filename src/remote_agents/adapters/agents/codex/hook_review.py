"""Recognize the complete startup review in Codex 0.171–0.174."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

_CHOICES = (
    "1. Review hooks",
    "2. Trust all and continue",
    "3. Continue without trusting (hooks won't run)",
)


def menu(screen: str) -> tuple[int, int] | None:
    """Return the count and selected row only on the standalone native menu."""
    rows = [line.rstrip() for line in screen.splitlines() if line.strip()]
    if len(rows) != 7 or rows[0] != "  Hooks need review":
        return None
    count = re.fullmatch(r"  (1 hook is|[1-9][0-9]{0,5} hooks are) new or changed\.", rows[1])
    if (
        count is None
        or rows[2] != "  Hooks can run outside the sandbox after you trust them."
        or rows[-1] != "  enter confirm · esc skip"
    ):
        return None
    if count[1] == "1 hooks are":
        return None
    cursor = []
    for index, (line, choice) in enumerate(zip(rows[3:6], _CHOICES, strict=True), start=1):
        if line == f"› {choice}":
            cursor.append(index)
        elif line != f"  {choice}":
            return None
    return (int(count[1].split()[0]), cursor[0]) if len(cursor) == 1 else None


def highlighted(styled: str, cursor: int) -> bool:
    """The native high-contrast selection, absent from a transcript quoting the menu."""
    return f"\x1b[1;7m› {_CHOICES[cursor - 1]}" in styled


def current_set(result: object, folder: Path, count: int) -> str | None:
    """Identify changes in the currently configured hooks. The popup owns a separate snapshot."""
    pending = pending_hooks(result, folder)
    if pending is None or len(pending) != count:
        return None
    return hashlib.sha256(json.dumps(sorted(pending.items())).encode()).hexdigest()


def pending_hooks(result: object, folder: Path) -> dict[str, str] | None:
    """The enabled hooks Codex will not run until the owner trusts them, by key, or None when the
    answer cannot be read whole."""
    if (
        not isinstance(result, dict)
        or not isinstance(data := result.get("data"), list)
        or len(data) != 1
    ):
        return None
    entry = data[0]
    if (
        not isinstance(entry, dict)
        or entry.get("cwd") != str(folder)
        or entry.get("errors") != []
        or entry.get("warnings") != []
        or not isinstance(entry.get("hooks"), list)
    ):
        return None
    pending = {}
    for hook in entry["hooks"]:
        if not isinstance(hook, dict) or type(hook.get("enabled")) is not bool:
            return None
        status = hook.get("trustStatus")
        if status not in ("managed", "trusted", "untrusted", "modified"):
            return None
        if not hook["enabled"] or status in ("managed", "trusted"):
            continue
        key, digest = hook.get("key"), hook.get("currentHash")
        if (
            not isinstance(key, str)
            or not key
            or key in pending
            or not isinstance(digest, str)
            # 0.174 hashes a plugin hook as `sha256:<hook>/sha256:<plugin>` (a live
            # `hooks/list`, 2026-12-06); a user hook keeps the single form.
            or not re.fullmatch(r"sha256:[0-9a-f]{64}(?:/sha256:[0-9a-f]{64})?", digest)
        ):
            return None
        pending[key] = digest
    return pending
