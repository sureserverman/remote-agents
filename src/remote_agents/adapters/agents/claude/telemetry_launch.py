"""How a Claude launch is told to export its events to this service.

Measured on Claude Code 2.1.358 (`docs/acceptance-claude-telemetry.md`). The `LOGS_` names leave an
export of metrics the owner has of their own where it was. Claude takes a variable from the `env` of
the owner's settings before the one in its environment, and `--settings` before both. So what would
export prompts, answers, commands or whole requests is set to 0 there, and so is a compression the
owner chose for an export of their own, which the service does not read. The token is not there:
other users can read a command line.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from remote_agents.ports.session_telemetry import (
    TELEMETRY_HEADER,
    TelemetryLaunch,
    TelemetryLaunchContext,
)

_EXPORTER = "OTEL_LOGS_EXPORTER"
_WORDS = (
    "OTEL_LOG_USER_PROMPTS",
    "OTEL_LOG_ASSISTANT_RESPONSES",
    "OTEL_LOG_TOOL_DETAILS",
    "OTEL_LOG_RAW_API_BODIES",
)
_OURS = {**dict.fromkeys(_WORDS, "0"), "OTEL_EXPORTER_OTLP_LOGS_COMPRESSION": "none"}
_SETTINGS_BYTES = 4 * 1024 * 1024
_READ = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC


def telemetry_launch(context: TelemetryLaunchContext) -> TelemetryLaunch | None:
    """What the launch gains, or None for an owner whose events go to a collector of their own."""
    if any(_exports_events(path) for path in _settings_files(context)):
        return None
    return TelemetryLaunch(
        {
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            _EXPORTER: "otlp",
            "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL": "http/json",
            "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": f"http://127.0.0.1:{context.port}/v1/logs",
            "OTEL_EXPORTER_OTLP_LOGS_HEADERS": f"{TELEMETRY_HEADER}={context.token}",
            "OTEL_LOGS_EXPORT_INTERVAL": "1000",
        },
        ("--settings", json.dumps({"env": _OURS})),
    )


def _settings_files(context: TelemetryLaunchContext) -> tuple[Path, ...]:
    return (
        context.home / ".claude" / "settings.json",
        context.folder / ".claude" / "settings.json",
        context.folder / ".claude" / "settings.local.json",
    )


def _exports_events(path: Path) -> bool:
    document = _document(path)
    environment = document.get("env") if isinstance(document, dict) else None
    return isinstance(environment, dict) and bool(environment.get(_EXPORTER))


def _document(path: Path) -> object:
    """What a settings file holds, or None. A project's can be a link to anything, and the caller
    is a whole service that waits."""
    try:
        file = os.open(path, _READ)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(file).st_mode):
            return None
        with os.fdopen(file, "rb", closefd=False) as opened:
            raw = opened.read(_SETTINGS_BYTES + 1)
        return None if len(raw) > _SETTINGS_BYTES else json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        os.close(file)
