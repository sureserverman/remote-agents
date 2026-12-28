"""The generated Pi extension, run by node the way Pi runs it: a factory given `pi`, then events.

What the handlers are given is what Pi gave a probe in the pane (`docs/acceptance-pi-events.md`);
the fixtures of that measurement are the events here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from remote_agents.adapters.agents.pi.extension import EXTENSION_FILE, extension_source

FIXTURES = Path(__file__).resolve().parents[1] / "provider_contract" / "fixtures" / "pi"
SESSION = "sess-pi"
SECRET = "SENTINEL-must-not-leave"
"""What every part of Pi's context that no report may name says here."""

_HARNESS = """
import { readFileSync, writeFileSync } from "node:fs";
const [module, steps, seen] = process.argv.slice(2);
const load = (n) => import(`${module}?load=${n}`);
let handlers = {};
const pi = { on: (name, handler) => { (handlers[name] ??= []).push(handler); } };
(await load(0)).default(pi);
const subscribed = Object.keys(handlers).sort();
const returned = [];
const began = Date.now();
let loads = 0;
for (const { event, context, raw, reload } of JSON.parse(readFileSync(steps, "utf8"))) {
  if (reload) { handlers = {}; (await load(++loads)).default(pi); }
  const ctx = raw ? context : {
    mode: context.mode,
    cwd: "SENTINEL-must-not-leave",
    model: { id: "SENTINEL-must-not-leave" },
    getSystemPrompt: () => "SENTINEL-must-not-leave",
    signal: context.aborted === undefined ? undefined : { aborted: context.aborted },
    sessionManager: {
      getSessionId: () => context.session_id,
      getSessionFile: () => context.session_file,
      getCwd: () => "SENTINEL-must-not-leave",
      getSessionName: () => "SENTINEL-must-not-leave",
    },
  };
  for (const handler of handlers[event?.type ?? "agent_end"] ?? []) {
    const value = await handler(event, ctx); // as Pi's own runner does
    returned.push(value === undefined ? "nothing" : String(value));
  }
}
writeFileSync(seen, JSON.stringify({ subscribed, returned, milliseconds: Date.now() - began }));
"""

_CAPTURE = """
import os, sys, time
try:
    os.close(os.open(sys.argv[1] + ".first", os.O_CREAT | os.O_EXCL))
    time.sleep(float(sys.argv[2]))  # one command alone, so another started beside it writes first
except FileExistsError:
    pass
with open(sys.argv[1], "ab") as log:
    log.write(sys.stdin.buffer.read() + b"\\n")
"""


@dataclass(frozen=True)
class Run:
    reports: list[dict[str, Any]]
    """What the reporting command was given, in the order it was given it."""
    subscribed: list[str]
    returned: list[str]
    milliseconds: int
    """How long Pi's own side waited for the handlers."""


def saved(name: str, *, session_file: Path | None = None) -> dict[str, Any]:
    """One measured event with what its handler was told beside it."""
    step = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    step["context"]["session_file"] = None if session_file is None else str(session_file)
    return step


def run_extension(
    root: Path,
    steps: list[dict[str, Any]],
    *,
    session_id: str | None = SESSION,
    command: list[str] | None = None,
    first_takes: float = 0,
    wait_milliseconds: int = 30_000,
    timeout: float = 60,
    edit: tuple[str, str] | None = None,
) -> Run:
    node = shutil.which("node")
    if node is None:
        pytest.skip("no `node` on this machine, so the generated extension cannot be run")
    log, capture, seen = root / "reports", root / "capture.py", root / "seen.json"
    capture.write_text(_CAPTURE, encoding="utf-8")
    source = extension_source(
        command or [sys.executable, str(capture), str(log), str(first_takes)],
        wait_milliseconds=wait_milliseconds,
    )
    if edit is not None:
        assert source.count(edit[0]) == 1, "the edit found nothing to change, so it proves nothing"
        source = source.replace(*edit)
    # `.mjs`, because node alone reads a bare `.js` as CommonJS; Pi's loader takes either.
    module = root / f"{EXTENSION_FILE.stem}.mjs"
    module.write_text(source, encoding="utf-8")
    harness = root / "harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")
    given = root / "steps.json"
    given.write_text(json.dumps(steps), encoding="utf-8")
    environment = {"PATH": "/usr/bin:/bin", "HOME": str(root)}
    if session_id is not None:
        environment["REMOTE_AGENTS_SESSION_ID"] = session_id
    finished = subprocess.run(
        [node, str(harness), module.as_uri(), str(given), str(seen)],
        capture_output=True,
        env=environment,
        timeout=timeout,
    )
    assert finished.returncode == 0, finished.stderr.decode()
    told = json.loads(seen.read_text(encoding="utf-8"))
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return Run(
        [json.loads(line) for line in lines],
        told["subscribed"],
        told["returned"],
        told["milliseconds"],
    )
