"""Helpers for the disposable OpenCode parity drill and its sanitized receipts.

The checker owns the fixed release inventory. This module only writes a receipt for an
observation that actually happened. It refuses to write credentials, URLs, links, transcripts
or raw commands, and it refuses to overwrite an existing case/surface receipt so a drill cannot
silently replace earlier evidence.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_CLI_VERSION = "opencode v2.5.1"

_FORBIDDEN_KEYS = {
    "password",
    "passwords",
    "token",
    "tokens",
    "secret",
    "secrets",
    "credential",
    "credentials",
    "url",
    "urls",
    "link",
    "links",
    "transcript",
    "transcripts",
    "command",
    "commands",
    "prompt",
    "prompts",
    "argv",
    "stdin",
    "stdout",
    "stderr",
    "raw",
    "body",
    "headers",
    "authorization",
    "auth",
    "api_key",
    "apikey",
}
_URL = re.compile(r"(?i)\b(?:https?|wss?|ftp)://")
_CONNECT = re.compile(r"/auth/connect/", re.IGNORECASE)
_SECRET = re.compile(
    r"(?i)(?:opencode_password|authorization:|bearer\s+\S+|api[_-]?key\s*[=:]"
    r"|password\s*[=:]|secret\s*[=:]|token\s*[=:])"
)
_RAW_COMMAND = re.compile(r"(?i)(?:^|\s)(?:echo|cat|rm|mv|cp|curl|wget|bash|sh|python3?|node)\s+\S")
_SHELL_META = re.compile(r"[;&|`$]")
_ALLOWED_FACT_TYPES = (bool, int, str)


def current_revision(root: Path = ROOT) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        text=True,
        timeout=15,
    ).strip()


def find_node() -> str | None:
    """Locate the JavaScript runtime used by the generated OpenCode plugin."""
    return shutil.which("node")


def cli_version(executable: Path) -> str:
    return subprocess.check_output([str(executable), "--version"], text=True, timeout=15).strip()


def _redaction_issue(value: object, path: str = "") -> str | None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            if key_text.lower() in _FORBIDDEN_KEYS:
                return f"forbidden_key:{path}{key_text}"
            issue = _redaction_issue(child, f"{path}{key_text}.")
            if issue:
                return issue
        return None
    if isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            issue = _redaction_issue(child, f"{path}{index}.")
            if issue:
                return issue
        return None
    if isinstance(value, str):
        if _URL.search(value):
            return f"url:{path}"
        if _CONNECT.search(value):
            return f"connect_link:{path}"
        if _SECRET.search(value):
            return f"secret:{path}"
        if "\n" in value or "\r" in value:
            return f"transcript:{path}"
        if _RAW_COMMAND.search(value):
            return f"raw_command:{path}"
        if _SHELL_META.search(value):
            return f"shell_text:{path}"
    return None


def measured_controls(*, positive: bool, negative: bool) -> dict[str, str]:
    if positive is not True or negative is not True:
        raise ValueError("both controls must have been observed")
    return {"positive": "passed", "negative": "passed"}


def report_measurement(
    request, case: str, facts: Mapping[str, bool], *, positive: bool, negative: bool
) -> None:
    """Attach only checked booleans to the exact pytest node that observed them."""
    if not facts or not all(type(v) is bool for v in facts.values()):
        raise ValueError("expected boolean measurements")
    record = {"facts": facts, "controls": measured_controls(positive=positive, negative=negative)}
    request.node.user_properties.append((case, json.dumps(record)))


class EvidenceWriter:
    """Write sanitized JSON receipts into one evidence directory."""

    def __init__(
        self,
        directory: Path,
        *,
        revision: str | None = None,
        cli: str = EXPECTED_CLI_VERSION,
        root: Path = ROOT,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.revision = revision or current_revision(root)
        self.cli = cli

    def write(
        self,
        case: str,
        surface: str,
        facts: Mapping[str, Any],
        *,
        controls: Mapping[str, str],
        evidence_class: str = "live_local",
        observed_result: str = "passed",
        earlier_evidence: bool = False,
        implementation_digests: Mapping[str, str] | None = None,
    ) -> Path:
        if observed_result != "passed":
            raise ValueError("only a qualified observation may be recorded here")
        if not facts:
            raise ValueError("a receipt requires observed facts")
        for key, value in facts.items():
            if not isinstance(key, str) or not key or key.lower() in _FORBIDDEN_KEYS:
                raise ValueError(f"unsafe fact key: {key!r}")
            if not isinstance(value, _ALLOWED_FACT_TYPES):
                raise ValueError(f"fact {key!r} has an unsafe or unsupported type")
        issue = _redaction_issue({"facts": dict(facts)})
        if issue is not None:
            raise ValueError(f"redaction failed: {issue}")
        if controls is None:
            raise ValueError("receipt controls must be supplied explicitly")
        checked_controls = dict(controls)
        if set(checked_controls) != {"positive", "negative"} or any(
            value != "passed" for value in checked_controls.values()
        ):
            raise ValueError("receipt controls must record both passed positive and negative")

        receipt: dict[str, Any] = {
            "schema": 1,
            "case": case,
            "surface": surface,
            "source_commit": self.revision,
            "cli_version": self.cli,
            "evidence_class": evidence_class,
            "observed_result": observed_result,
            "facts": dict(facts),
            "controls": checked_controls,
        }
        if earlier_evidence:
            receipt["earlier_evidence"] = True
        if implementation_digests is not None:
            receipt["implementation_digests"] = dict(implementation_digests)
        issue = _redaction_issue(
            {key: value for key, value in receipt.items() if key != "source_commit"}
        )
        if issue is not None:
            raise ValueError(f"receipt failed redaction: {issue}")

        safe_case = re.sub(r"[^a-zA-Z0-9_.-]", "_", case)
        safe_surface = re.sub(r"[^a-zA-Z0-9_.-]", "_", surface)
        path = self.directory / f"{safe_case}.{safe_surface}.json"
        if path.exists():
            raise FileExistsError(f"receipt already exists: {path.name}")
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        return path

    def write_case(
        self,
        case: str,
        facts: Mapping[str, Any],
        *,
        controls: Mapping[str, str],
        surfaces: tuple[str, ...] = ("host",),
        **kwargs: Any,
    ) -> list[Path]:
        return [
            self.write(case, surface, facts, controls=controls, **kwargs) for surface in surfaces
        ]
