#!/usr/bin/env python3
"""Antigravity statusLine command: capture usage, chain a base, draw core plan progress.

Reads the statusLine JSON from stdin, records the run-bound context sample through the
sibling usage-capture.py, optionally runs a chained base command with the same stdin,
and renders the core plan-progress.py text (ANSI colours, ordering, width rules and row
selection unchanged), bounded to a small number of lines and bytes.
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
PLAN_PROGRESS = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
USAGE_CAPTURE = HERE / "usage-capture.py"
MAX_STDIN = 256 * 1024
BASE_TIMEOUT = 1.5
CAPTURE_TIMEOUT = 1.0


def _timeout(name, default):
    try:
        value = float(os.environ.get(name, default))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def _capture(raw):
    try:
        subprocess.run([sys.executable, "-B", str(USAGE_CAPTURE), "--write"],
                       input=raw, capture_output=True,
                       timeout=_timeout("ANTIGRAVITY_STATUSLINE_CAPTURE_TIMEOUT",
                                        CAPTURE_TIMEOUT),
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except Exception:
        pass


def _cwd(payload):
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if isinstance(cwd, str) and os.path.isdir(cwd):
        return cwd
    ws = payload.get("workspace") if isinstance(payload, dict) else None
    if isinstance(ws, dict):
        for key in ("current_dir", "project_dir", "repo_root"):
            value = ws.get(key)
            if isinstance(value, str) and os.path.isdir(value):
                return value
    return None


def _run(argv, raw, cwd, timeout):
    try:
        r = subprocess.run(argv, input=raw, capture_output=True, timeout=timeout,
                           cwd=cwd, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        if r.returncode != 0:
            return ""
        return r.stdout.decode("utf-8", "replace").rstrip("\r\n")
    except Exception:
        return ""


def _bound(text, max_lines, max_bytes):
    lines = text.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        if max_lines == 1:
            lines = ["…"]
        else:
            lines = lines[:max_lines - 1] + ["…"]
    out = "\n".join(lines)
    data = out.encode("utf-8", "replace")
    if max_bytes > 0 and len(data) > max_bytes:
        tail = "…".encode("utf-8")
        keep = max(0, max_bytes - len(tail))
        cut = data[:keep]
        while cut:
            try:
                cut.decode("utf-8")
                break
            except UnicodeDecodeError:
                cut = cut[:-1]
        out = (cut + tail).decode("utf-8", "replace")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="", help="existing statusLine command to chain")
    ap.add_argument("--max-lines", type=int, default=8)
    ap.add_argument("--max-bytes", type=int, default=4096)
    args = ap.parse_args(argv)
    raw = sys.stdin.buffer.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        raw = b""
    raw_text = raw.decode("utf-8", "replace")
    try:
        payload = json.loads(raw_text) if raw_text.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    cwd = _cwd(payload)
    pieces = []
    base = args.base.strip()
    if base:
        base_out = _run(["/bin/sh", "-c", base], raw, cwd, BASE_TIMEOUT)
        if base_out:
            pieces.append(base_out)
    if "plan-progress.py" not in base and "statusline.py" not in base:
        bar_timeout = _timeout("ANTIGRAVITY_STATUSLINE_BAR_TIMEOUT", 5.0)
        bar = _run([sys.executable, "-B", str(PLAN_PROGRESS)], raw, cwd, bar_timeout)
        if bar:
            pieces.append(bar)
    text = _bound("\n".join(pieces), max(0, args.max_lines), max(0, args.max_bytes))
    _capture(raw)
    if text:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
