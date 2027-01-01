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
import * as fs from "node:fs";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
const [module, steps, seen, inbox] = process.argv.slice(2);
const load = (n) => import(`${module}?load=${n}`);
let handlers = {};
let idle = true, refuses = false, turn = false, pending = false, atOnce = false;
let usage = undefined;
let entries = [];
const sent = [], looks = [], steps_seen = [];
const say = async (event, ctx) => {
  for (const handler of handlers[event.type] ?? []) {
    const value = await handler(event, ctx); // as Pi's own runner does
    returned.push(value === undefined ? "nothing" : String(value));
  }
};
const pi = {
  on: (name, handler) => { (handlers[name] ??= []).push(handler); },
  // Pi's own answers nothing, and tells of the message once it has it (1.12.0).
  sendUserMessage: (...given) => {
    sent.push(given);
    const message = { role: "user", content: [{ type: "text", text: given[0] }] };
    // A steered one waits for the turn's next step, and is told of only then.
    if (given[1]?.deliverAs === "steer" && !idle && !atOnce) {
      if (!refuses) setTimeout(() => { pending = true; }, 0);
      return;
    }
    if (!refuses) setTimeout(() => say({ type: "message_start", message }, now), 5);
  },
};
let now = null;
const put = ({ name, text, mode = 0o600, link, folder, age = 0 }) => {
  const [made, last] = [`${inbox}/.${name}.part`, `${inbox}/${name}`];
  if (folder) return fs.mkdirSync(last);
  writeFileSync(made, text, { mode });
  fs.chmodSync(made, mode);
  fs.utimesSync(made, Date.now() / 1000 - age, Date.now() / 1000 - age);
  if (link) { fs.renameSync(made, link); fs.symlinkSync(link, made); }
  fs.renameSync(made, last);
};
const look = () => Object.fromEntries(
  fs.readdirSync(inbox).sort().map((name) => [name, readFileSync(`${inbox}/${name}`, "utf8")]),
);
// Every file beside the inboxes that says what a session does, whole or not: its mode and text.
const folder = `${dirname(dirname(inbox))}/steps`;
const doing = () => Object.fromEntries(
  (fs.existsSync(folder) ? fs.readdirSync(folder) : []).map((name) => {
    const file = `${folder}/${name}`;
    return [name, [fs.lstatSync(file).mode & 0o777, readFileSync(file, "utf8")]];
  }),
);
(await load(0)).default(pi);
const subscribed = Object.keys(handlers).sort();
const returned = [];
const began = Date.now();
let loads = 0;
for (const step of JSON.parse(readFileSync(steps, "utf8"))) {
  const { event, context, raw, reload } = step;
  if (step.idle !== undefined) idle = step.idle;
  if (step.refuses !== undefined) refuses = step.refuses;
  if (step.turn !== undefined) [turn, idle] = [step.turn, !step.turn];
  if (step.atOnce !== undefined) atOnce = step.atOnce;
  if ("usage" in step) usage = step.usage ?? undefined;
  if ("entries" in step) entries = step.entries;
  if (step.put) put(step.put);
  if (step.wait) await new Promise((resolve) => setTimeout(resolve, step.wait));
  if (step.look) looks.push(look());
  if (step.doing) steps_seen.push(doing());
  if (!("context" in step)) continue;
  if (reload) { handlers = {}; (await load(++loads)).default(pi); }
  const ctx = raw ? context : {
    mode: context.mode,
    cwd: "SENTINEL-must-not-leave",
    model: { id: "SENTINEL-must-not-leave" },
    getSystemPrompt: () => "SENTINEL-must-not-leave",
    isIdle: () => idle,
    hasPendingMessages: () => pending,
    getContextUsage: () => { if (usage === "throws") throw new Error(); return usage; },
    get signal() {
      if (context.aborted !== undefined) return { aborted: context.aborted };
      return turn ? { aborted: turn === "aborted" } : undefined;
    },
    sessionManager: {
      getSessionId: () => context.session_id,
      getSessionFile: () => context.session_file,
      getEntries: () => { if (entries === "throws") throw new Error(); return entries; },
      getCwd: () => "SENTINEL-must-not-leave",
      getSessionName: () => "SENTINEL-must-not-leave",
    },
  };
  now = ctx;
  for (const handler of handlers[event?.type ?? "agent_end"] ?? []) {
    const value = await handler(event, ctx);
    returned.push(value === undefined ? "nothing" : String(value));
  }
}
const milliseconds = Date.now() - began;
const told = { subscribed, returned, milliseconds, sent, looks, steps_seen };
writeFileSync(seen, JSON.stringify(told));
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
    sent: list[list[Any]]
    """What `sendUserMessage` was called with, each time."""
    looks: list[dict[str, str]]
    """What the inbox held at each `look`: every file's name and text."""
    steps: list[dict[str, tuple[int, str]]]
    """What the folder of the steps held at each `doing`: every file's name, mode and text."""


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
    inbox: Path | None = None,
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
    if inbox is not None:
        environment["REMOTE_AGENTS_MESSAGE_INBOX"] = str(inbox)
    finished = subprocess.run(
        [node, str(harness), module.as_uri(), str(given), str(seen), str(inbox)],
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
        told["sent"],
        told["looks"],
        [{name: tuple(file) for name, file in seen.items()} for seen in told["steps_seen"]],
    )
