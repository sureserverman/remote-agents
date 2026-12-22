"""What a test of OpenCode's context window needs: its model list, service record and database.

The list is the shape 2.6.4 answered `GET /api/model` with on 2026-12-21, cut to the fields this
project reads and the ones it must not keep.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

FLASH = ("ollama-cloud", "deepseek-v4.1-flash:1214")
PRO = ("ollama-cloud", "deepseek-v4-pro")
WINDOWS = {FLASH: 1_048_576, PRO: 262_144}


def model_row(provider: str, model: str, context: object) -> dict:
    return {
        "id": model,
        "modelID": model,
        "providerID": provider,
        "settings": {"apiKey": "must-not-be-kept"},
        "limit": {"context": context, "output": 32_000},
    }


def model_list(windows: Mapping[tuple[str, str], object] = WINDOWS) -> dict:
    return {
        "location": {"directory": "/somewhere"},
        "data": [
            model_row(provider, model, context) for (provider, model), context in windows.items()
        ],
    }


def service_record(home: Path, url: str, *, pid: int = 4242) -> None:
    path = home / ".local" / "state" / "opencode" / "service.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"id": "svc", "version": "2.6.4", "url": url, "pid": pid, "password": "not-real"}
    path.write_text(json.dumps(document), encoding="utf-8")


def opencode_database(home: Path, *turns: tuple[int | None, tuple[str, str] | None]) -> Path:
    """One v2 session whose assistant rows, oldest first, carry these counts and models."""
    path = home / "opencode.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE session_v2 (id TEXT, directory TEXT, parent_id TEXT);"
        "CREATE TABLE session_message (session_id TEXT, type TEXT, time_created INTEGER,"
        " seq INTEGER, data TEXT);"
    )
    connection.execute("INSERT INTO session_v2 VALUES ('ses_1', ?, NULL)", (str(home),))
    for seq, (count, model) in enumerate(turns):
        data: dict = {}
        if count is not None:
            data["tokens"] = {
                "input": count,
                "output": 0,
                "reasoning": 0,
                "cache": {"read": 0, "write": 0},
            }
        if model is not None:
            data["model"] = {"id": model[1], "providerID": model[0], "variant": "high"}
        connection.execute(
            "INSERT INTO session_message VALUES ('ses_1', 'assistant', 1, ?, ?)",
            (seq, json.dumps(data)),
        )
    connection.commit()
    connection.close()
    return path
