"""The JavaScript Pi loads, generated so that the command it runs is fixed at install.

Pi takes no hook commands: it loads each file of its `extensions` folder and runs it inside its
own process (DEC-076). What the file may read and when Pi says it are measured in
`docs/acceptance-pi-events.md`, and its text says why it does each thing. The spool admits its
reports through `HOOK_LICENCE` again: this file lies in the owner's folder, where it can be
changed by hand.
"""

from __future__ import annotations

import json
from pathlib import Path

#: Where it goes, under Pi's agent folder.
EXTENSION_FILE = Path("extensions") / "remote-agents.js"

EXTENSION_MARKER = "// remote-agents activity extension for Pi -- GENERATED FILE"
"""The first bytes of every file generated here, by which removal knows one of ours."""

#: How long one report may take before its command is ended. It takes 110 to 139 ms.
_WAIT_MILLISECONDS = 5000

_SOURCE = """, do not edit.
//
// Written by `remote-agents install-agent-hooks --provider pi`, and deleted by the same command
// with `--remove`. The text comes from src/remote_agents/adapters/agents/pi/extension.py.
//
// It tells remote-agents when a turn of a session it started begins and ends, how it ended, the
// last words of the answer, and Pi's own id for the conversation. It sends nothing else, it
// answers Pi nothing, and nothing that goes wrong here reaches Pi.

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";

const COMMAND = @COMMAND@;
const SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID";
const WAIT_MILLISECONDS = @WAIT@;
const DETAIL_CHARACTERS = 4096;

// The reports still to be made, one after another: a turn can end before the command that tells
// of its start has. Kept on the process, because Pi loads this file again on `/reload`.
const QUEUE = Symbol.for("remote-agents.activity.pi");

function run(report) {
  return new Promise((resolve) => {
    // Not in the project's folder: `python -m` would import from it.
    const child = spawn(COMMAND[0], COMMAND.slice(1), {
      cwd: "/",
      stdio: ["pipe", "ignore", "ignore"],
    });
    // Only while Pi runs: a command that hangs as Pi quits is left to end by itself.
    const waited = setTimeout(() => {
      child.kill("SIGKILL");
      child.unref();
      resolve();
    }, WAIT_MILLISECONDS);
    const finish = () => {
      clearTimeout(waited);
      resolve();
    };
    child.on("error", finish);
    child.on("close", finish);
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(report));
  });
}

function send(report) {
  const before = globalThis[QUEUE] ?? Promise.resolve();
  globalThis[QUEUE] = before.then(() => run(report)).catch(() => {});
}

// Only the signal tells an interrupted command: its message says `error`. A `stopReason` that is
// not known here is an ordinary end.
function outcome(event, ctx) {
  if (ctx.signal?.aborted) return { reason: "interrupted" };
  const answer = event.messages.findLast((message) => message.role === "assistant");
  if (answer?.stopReason === "error") return { reason: "failed" };
  const words = (answer?.content ?? [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join(" ")
    .slice(0, DETAIL_CHARACTERS);
  return words ? { reason: "finished", detail: words } : { reason: "finished" };
}

export default function (pi) {
  let ended = null;

  // Every handler returns nothing: a value returned to Pi is an answer. One in `print` mode
  // belongs to a Pi that a command inside the session started, with the session's own variable.
  const on = (name, handler) => {
    pi.on(name, (event, ctx) => {
      try {
        if (!process.env[SESSION_VARIABLE] || ctx.mode !== "tui") return;
        handler(event, ctx, ctx.sessionManager.getSessionId());
      } catch (error) {}
    });
  };

  // A new conversation has no file until its first answer ends, and cannot be resumed before.
  on("session_start", (event, ctx, session) => {
    const file = ctx.sessionManager.getSessionFile();
    if (file && existsSync(file)) {
      send({ hook_event_name: "session_start", session_id: session });
    }
  });
  on("agent_start", (event, ctx, session) => {
    send({ hook_event_name: "agent_start", session_id: session });
  });
  // Not the end of the turn: Pi may try again, or go on to a queued message.
  on("agent_end", (event, ctx) => {
    ended = outcome(event, ctx);
  });
  on("agent_settled", (event, ctx, session) => {
    send({
      hook_event_name: "agent_settled",
      session_id: session,
      reason: "finished",
      ...ended,
    });
    ended = null;
  });
}
"""


def extension_source(command: list[str], *, wait_milliseconds: int = _WAIT_MILLISECONDS) -> str:
    """The file's text, with the reporting command as the words it is started with."""
    source = _SOURCE.replace("@WAIT@", str(wait_milliseconds))
    return EXTENSION_MARKER + source.replace("@COMMAND@", json.dumps(command))
