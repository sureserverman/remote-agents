"""The JavaScript Pi loads, generated so that the command it runs is fixed at install.

Pi takes no hook commands: it loads each file of its `extensions` folder and runs it inside its
own process (DEC-076). What the file may read and when Pi says it are measured in
`docs/acceptance-pi-events.md`, and its text says why it does each thing. The spool admits its
reports through `HOOK_LICENCE` again: this file lies in the owner's folder, where it can be
changed by hand.

It also hands Pi the messages the service leaves in the session's inbox, and `PiMessageRoute` is
the other end of that. What Pi does with one is measured in `docs/acceptance-pi-message-route.md`,
and with one for the turn that runs in `docs/acceptance-steer.md`.

And it leaves beside them how full Pi says the conversation is and what it has used, as numbers,
which `reported_context.py` reads. What Pi counts is measured in `docs/acceptance-session-spend.md`.

While Pi runs a tool it says so in the session's step file, which `current_steps.py` describes.
What Pi tells of a tool, and what hearing it costs, is measured in
`docs/acceptance-pi-live-steps.md`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from remote_agents.adapters.agents.turn_markers import STEPS_DIRECTORY
from remote_agents.ports.current_step import MAXIMUM_STEP_CHARACTERS
from remote_agents.ports.session_identity import MESSAGE_INBOX_VARIABLE

#: Where it goes, under Pi's agent folder.
EXTENSION_FILE = Path("extensions") / "remote-agents.js"

EXTENSION_MARKER = "// remote-agents activity extension for Pi -- GENERATED FILE"
"""The first bytes of every file generated here, by which removal knows one of ours."""

#: How long one report may take before its command is ended. It takes 110 to 139 ms.
_WAIT_MILLISECONDS = 5000

CONTEXT_FILE = "context"
"""In the session's inbox: the tokens in use, the model's window, and the conversation's tokens in
and out with their cost in dollars. Numbers alone, each as Pi counts it."""

MESSAGE_BYTES = 65536
"""The longest message handed over. Telegram's own longest is a quarter of it at most."""
MESSAGE_SECONDS = 10
"""How old a message may be when it is taken. The service has stopped waiting long before."""

_SOURCE = """, do not edit.
//
// Written by `remote-agents install-agent-hooks --provider pi`, and deleted by the same command
// with `--remove`. The text comes from src/remote_agents/adapters/agents/pi/extension.py.
//
// It tells remote-agents when a turn of a session it started begins and ends, how it ended, the
// last words of the answer, and Pi's own id for the conversation. It hands Pi each message that
// remote-agents leaves in the session's inbox, as the owner's own, and leaves there how full the
// conversation is and what it has used, as five numbers. While Pi runs a tool, one private file
// names it, with its command or the name of the file it changes, and is gone with the tool. It
// sends nothing else, it answers Pi nothing, and nothing that goes wrong here reaches Pi.

import { spawn } from "node:child_process";
import {
  closeSync,
  constants,
  existsSync,
  fstatSync,
  lstatSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { basename, dirname, join } from "node:path";

const COMMAND = @COMMAND@;
const SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID";
const WAIT_MILLISECONDS = @WAIT@;
const DETAIL_CHARACTERS = 4096;

const INBOX_VARIABLE = "@INBOX@";
const VERSION = "@VERSION@";
const LOOK_MILLISECONDS = 200;
const MESSAGE_BYTES = @BYTES@;
const MESSAGE_MILLISECONDS = @AGE@;
const STEP_CHARACTERS = @CHARACTERS@;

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

function oneLine(said) {
  if (typeof said !== "string") return "";
  const line = said.slice(0, 4096).replace(/\\s+/g, " ").trim();
  return line.length > STEP_CHARACTERS ? `${line.slice(0, STEP_CHARACTERS - 1)}…` : line;
}

// A tool as the page says it. The arguments are the model's own and not checked by Pi yet, so
// any may be missing. The others hold the text of files, and are not read.
function doing(tool, given) {
  if (tool === "bash") return { kind: "command", text: oneLine(given.command) };
  if (tool === "edit" || tool === "write") {
    const path = given.path;
    return { kind: "file", text: typeof path === "string" ? oneLine(path.split("/").pop()) : "" };
  }
  return { kind: "tool", text: oneLine(tool) };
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

// Whole or not there at all, for the service reads it at any moment.
function put(path, text, made = `${path}.part`) {
  rmSync(made, { force: true });
  writeFileSync(made, text, { mode: 0o600, flag: "wx" });
  renameSync(made, path);
}

// The message, or null for a file the service would not write or no longer waits for.
function read(path) {
  const file = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const about = fstatSync(file);
    const ours = about.isFile() && about.uid === process.getuid() && (about.mode & 0o777) === 0o600;
    if (!ours || about.size > MESSAGE_BYTES) return null;
    if (Date.now() - about.mtimeMs > MESSAGE_MILLISECONDS) return null;
    return readFileSync(file, "utf8");
  } finally {
    closeSync(file);
  }
}

// A Pi that the owner or the model starts inside the session has the session's variables too.
function isAnothers(inbox) {
  try {
    const { pid } = JSON.parse(readFileSync(`${inbox}/ready`, "utf8"));
    return pid !== process.pid && process.kill(pid, 0);
  } catch (error) {
    return false;
  }
}

function wordsOf(message) {
  if (typeof message.content === "string") return message.content;
  return message.content.map((part) => part.text ?? "").join("");
}

// What the conversation used, from each request's own account of it and nothing else of an entry.
// Added up anew each time: a running count would be wrong after a reload or another conversation.
// The cache that a request reads is left out, for each one reads the whole conversation again.
function spent(entries) {
  const sum = { input: 0, output: 0, cost: 0 };
  for (const entry of entries) {
    const used = entry.message?.usage ?? entry.usage;
    if (!used) continue;
    sum.input += used.input + used.cacheWrite;
    sum.output += used.output;
    sum.cost += used.cost.total;
  }
  const whole = Number.isSafeInteger(sum.input) && Number.isSafeInteger(sum.output);
  return whole && Number.isFinite(sum.cost) && sum.input + sum.output > 0 ? sum : {};
}

export default function (pi) {
  let ended = null;
  let inbox = null;
  let looking = null;
  let handed = null; // the message Pi was given and has not told of yet
  const tools = new Map(); // each tool that has begun and not ended, by Pi's id of the call

  const answer = (token, word) => put(`${inbox}/${token}.done`, word);

  // Pi's call returns nothing, and Pi tells nobody that it refused. So a message is "sent" only
  // once Pi tells of it (`message_start`), and one is given at a time. One it never tells of gets
  // no answer, which the service reads as not confirmed.
  function deliver(token, kind, ctx) {
    const taken = `${inbox}/${token}.taken`;
    try {
      renameSync(`${inbox}/${token}.${kind}`, taken);
    } catch (error) {
      return; // the service took it back
    }
    let text = null;
    try {
      text = read(taken);
    } catch (error) {}
    rmSync(taken, { force: true, recursive: true });
    if (text === null) return answer(token, "failed");
    const steer = kind === "steer";
    const waits = handed && Date.now() - handed.since < MESSAGE_MILLISECONDS;
    if (waits) return answer(token, "busy");
    // An idle Pi would start a turn with it. One at work with no signal compacts, and refuses it.
    if (steer && ctx.isIdle()) return answer(token, "idle");
    if (steer ? ctx.signal?.aborted !== false : !ctx.isIdle()) return answer(token, "busy");
    handed = { token, text, steer, since: Date.now() };
    if (steer) pi.sendUserMessage(text, { deliverAs: "steer" });
    else pi.sendUserMessage(text);
  }

  function told() {
    const { token } = handed;
    handed = null;
    answer(token, "sent");
  }

  function look(ctx) {
    try {
      // The turn reads a steered message at its next step, which may be minutes away.
      if (handed?.steer && ctx.hasPendingMessages()) told();
      for (const name of readdirSync(inbox)) {
        const [, token, kind] = name.match(/^([0-9a-f]{32})\\.(msg|steer)$/) ?? [];
        if (token) deliver(token, kind, ctx);
      }
    } catch (error) {}
  }

  // Pi states no context after a compaction, until its next answer: then none is left here.
  function measure(event, ctx) {
    if (!inbox) return;
    const path = `${inbox}/@CONTEXT@`;
    const figures = {};
    try {
      const said = ctx.getContextUsage();
      const full = { tokens: said?.tokens, window: said?.contextWindow };
      if (Object.values(full).every(Number.isInteger)) Object.assign(figures, full);
    } catch (error) {}
    try {
      Object.assign(figures, spent(ctx.sessionManager.getEntries()));
    } catch (error) {}
    if (Object.keys(figures).length) put(path, JSON.stringify(figures));
    else rmSync(path, { force: true });
  }

  // The newest tool that still runs, in the session's own file, or no file. Pi waits for this
  // before it runs the tool. Never through a link in the folder's place.
  function showStep() {
    if (!inbox) return;
    const folder = join(dirname(dirname(inbox)), "@STEPS@");
    const file = join(folder, basename(inbox));
    const step = [...tools.values()].at(-1);
    try {
      if (step && !existsSync(folder)) mkdirSync(folder, { mode: 0o700 });
      if (!lstatSync(folder).isDirectory()) return;
      if (step) put(file, JSON.stringify({ step }), join(folder, `.pending-${process.pid}`));
      else rmSync(file, { force: true });
    } catch (error) {}
  }

  function forgetTools() {
    tools.clear();
    showStep();
  }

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
    // Made by the service as it starts the pane. Pi loads this file again for each conversation,
    // so a message goes to the one on the screen.
    const folder = process.env[INBOX_VARIABLE];
    if (!folder || !existsSync(folder) || isAnothers(folder)) return;
    inbox = folder;
    put(`${inbox}/ready`, JSON.stringify({ pid: process.pid, version: VERSION }));
    looking = setInterval(() => look(ctx), LOOK_MILLISECONDS);
    looking.unref();
    measure(event, ctx);
    forgetTools(); // what a Pi that was killed left
  });
  on("session_shutdown", () => {
    if (!looking) return;
    clearInterval(looking);
    looking = null;
    forgetTools();
    rmSync(`${inbox}/ready`, { force: true });
    rmSync(`${inbox}/@CONTEXT@`, { force: true });
  });
  // Each step of a turn, and what changes the figure between turns.
  on("turn_end", measure);
  on("session_compact", measure);
  on("session_tree", measure);
  on("model_select", measure);
  on("message_start", (event) => {
    if (event.message.role !== "user" || wordsOf(event.message) !== handed?.text) return;
    told();
  });
  on("agent_start", (event, ctx, session) => {
    send({ hook_event_name: "agent_start", session_id: session });
    forgetTools();
  });
  on("tool_execution_start", (event) => {
    const said = doing(event.toolName, event.args ?? {});
    const call = String(event.toolCallId).slice(0, 256);
    tools.set(event.toolCallId, { ...said, began_ms: Date.now(), call });
    showStep();
  });
  // Two tools of one answer overlap, and the second may end first.
  on("tool_execution_end", (event) => {
    if (tools.delete(event.toolCallId)) showStep();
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
    forgetTools();
    measure(event, ctx);
  });
}
"""


def _with_the_protocol(source: str) -> str:
    return (
        source.replace("@INBOX@", MESSAGE_INBOX_VARIABLE)
        .replace("@CONTEXT@", CONTEXT_FILE)
        .replace("@BYTES@", str(MESSAGE_BYTES))
        .replace("@AGE@", str(MESSAGE_SECONDS * 1000))
        .replace("@CHARACTERS@", str(MAXIMUM_STEP_CHARACTERS))
        .replace("@STEPS@", STEPS_DIRECTORY)
    )


def extension_version() -> str:
    """A digest of all the text but the command, so no change can be taken for the same file."""
    return hashlib.sha256(_with_the_protocol(_SOURCE).encode()).hexdigest()[:12]


EXTENSION_VERSION = extension_version()
"""What the extension in a pane says it is. A pane that runs another one has its messages typed."""


def extension_source(command: list[str], *, wait_milliseconds: int = _WAIT_MILLISECONDS) -> str:
    """The file's text, with the reporting command as the words it is started with."""
    source = _with_the_protocol(_SOURCE).replace("@WAIT@", str(wait_milliseconds))
    source = source.replace("@VERSION@", EXTENSION_VERSION)
    return EXTENSION_MARKER + source.replace("@COMMAND@", json.dumps(command))
