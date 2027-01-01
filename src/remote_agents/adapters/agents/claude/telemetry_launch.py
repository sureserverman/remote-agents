"""How a Claude launch is told to export its events to this service.

Measured on Claude Code 2.1.358 (`docs/acceptance-claude-telemetry.md`). The `LOGS_` names leave an
export of metrics the owner has of their own where it was. Claude takes a variable from the `env` of
the owner's settings before the one in its environment, and `--settings` before both. So what would
export prompts, answers, commands or whole requests is set to 0 there. The token is not: other users
can read a command line.
"""

from __future__ import annotations

import json
from pathlib import Path

from remote_agents.adapters.agents.hook_settings import read_settings_document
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
        ("--settings", json.dumps({"env": dict.fromkeys(_WORDS, "0")})),
    )


def _settings_files(context: TelemetryLaunchContext) -> tuple[Path, ...]:
    return (
        context.home / ".claude" / "settings.json",
        context.folder / ".claude" / "settings.json",
        context.folder / ".claude" / "settings.local.json",
    )


def _exports_events(path: Path) -> bool:
    environment = read_settings_document(path).get("env")
    return isinstance(environment, dict) and bool(environment.get(_EXPORTER))
