"""The JavaScript OpenCode loads, generated from Python so its command is fixed at install.

OpenCode has no hook-command mechanism: a third party runs code inside OpenCode's own
process by exporting a plugin factory from an ES module the config names. So this provider's
"hook" is a file of JavaScript, and this module is the only place its text exists.

**Generated rather than shipped**, for the reason `agent_event_command` records for the other
two providers: the interpreter that can import this package is known at install time and is not
reliably on the agent's `PATH`, so it is written into the file rather than resolved at run time.
A static asset could not carry it.

The directory entrypoint exports both generations. V2 runs inside a server, which may be the
host's shared one: that server runs every session, the owner's own included, and may carry the
environment of whichever pane started it. So the v2 half reads no identity from its environment.
Each event names its conversation, and the service's roster says which conversations are
managed; subagents and unrelated sessions are on no roster and send nothing. That check only
saves a process: the spool decides whose event it is (DEC-126). One server loads this file more
than once, and every copy sees every event, so each record carries the provider's event id for
the spool to count once.

**What it is allowed to read is the acceptance document's licensing section, written as
JavaScript** (`docs/acceptance-2026-09-06-opencode-activity.md`, measured against
`opencode 1.18.16` on 2026-09-06):

  * `session.created` / `session.updated` -> `properties.info.id` and `info.parentID`, read
    only to remember which sessions are sub-agents'; nothing is delivered for them.
  * `session.idle` -> nothing for a sub-agent's session: it is not the managed session
    finishing. Otherwise the occurrence, and `properties.sessionID` when it has the spool's id
    shape: OpenCode's own id for its session, sent as `session_id`. It names the conversation a
    restart resumes with `opencode --session <id>` (BL-134), and the spool keeps it in the
    conversation mark alone, never in a record. Which managed session the event belongs to
    still comes from `REMOTE_AGENTS_SESSION_ID`, which the same measurement proved visible to
    plugin code.
  * `permission.asked` -> `properties.permission` at most, as an **ask class** (DEC-074), never
    as `detail`.
  * Every other event type -> dropped **by name**, before anything is read. The measured stream
    carried 14 distinct types across two short runs, 90 `plugin.added` among them, so a handler
    that parsed first and filtered afterwards would be reading payloads it has no licence for.

**The v2 half also follows the work a turn leaves running**
(`docs/acceptance-paused-turns-opencode.md`, measured on 2.6.7 on 2026-12-31).
`experimental.job.updated` -> `data.info.id`, `.kind`, `.sessionID`, `.childSessionID` and
`.status`, kept in memory to count what runs when a turn ends. Three counts are sent, and nothing
else of a job: its `title`, `command`, `description` and `output` are never read.

**And it writes down what a managed session does now**
(`docs/acceptance-opencode-live-steps.md`, measured on 2.6.7 on 2026-12-31), as the file
`adapters/agents/current_steps.py` describes, itself: a process for each step made a turn seven
times as long. `session.tool.input.started` -> `data.name`; `session.tool.called` -> of
`data.input` only the key that names the tool's command or file: `command`, `path` or `patchText`;
their `data.id` and `data.assistantMessageID`, which an end repeats. Of a patch only the lines
that name its files are looked for, and only a file's own name is kept. The step is the newest
call that has begun and not ended, of the session or of a helper below it, and else a helper at
work. It stands only while the session's own turn runs.

A permission's `patterns`, `metadata`, `always`, `tool` and `id` are never named in the
generated source (the ids it reads are a session's, a job's and a model's). Two of them hold the
literal command the owner was asked to approve, which is the string this whole boundary exists
to keep out of a phone notification.

The spool refuses these fields again on the Python side, admitting only what OpenCode's
`HOOK_LICENCE` (`opencode/hooks.py`) lists. That is deliberate duplication and not a
redundancy: this file lives in the operator's config
directory where a hand-edit is possible, and the far end of the spool is a different process
that trusts nothing it reads.
"""

from __future__ import annotations

import json
from pathlib import Path

from remote_agents.adapters.agents.hook_settings import embedded_command
from remote_agents.adapters.agents.turn_markers import (
    CONVERSATION_OWNERS_DIRECTORY,
    STEPS_DIRECTORY,
)
from remote_agents.ports.current_step import MAXIMUM_STEP_CHARACTERS

#: Both generations resolve the package directory to its index module.
PLUGIN_RELATIVE_PATH = Path("remote-agents-activity/index.mjs")
LEGACY_PLUGIN_PATH = Path("remote-agents/activity-plugin.mjs")

#: How long the plugin waits for the spool command before giving up on one record.
#:
#: It waits at all because `session.idle` fires as OpenCode is finishing: a fire-and-forget
#: spawn would race the process's own exit and lose the record the owner most wants. It waits
#: *boundedly* because this runs inside the agent's event loop, where an unbounded wait is a
#: hung session. Measured on this host across five runs, the command it waits for costs about
#: 0.04s end to end (`python -m remote_agents agent-event --provider opencode` against a spool
#: directory), so this is roughly 125 times its cost -- long enough that a slow machine still
#: delivers, short enough that a broken install is a pause and not a hang. An earlier version of
#: this comment said 0.07s and "roughly seventy times", from a single run that included an
#: interpreter cold start; a close-out evaluator re-measured it.
_WAIT_MILLISECONDS = 5000

#: How long a paused session waits for a wake after its last work ended, before the plugin says
#: that the work is over (docs/acceptance-paused-turns-opencode.md).
#:
#: An ended job wakes its session with a new turn, and that turn's end is the finish. After a quiet
#: cancel or a deleted session no turn follows, and nothing in the event says which it will be.
#: Every one of 72 measured wakes began 13 to 39 ms after the job's end. This is 75 times the
#: longest: too short tells one piece of work as finished twice, too long only delays the finish of
#: work that was cancelled.
_SETTLE_MILLISECONDS = 3000

PLUGIN_MARKER = "// remote-agents activity plugin for OpenCode -- GENERATED FILE"
"""The first bytes of every file this project generates here, and how removal recognises one.

Removal deletes an executable file out of the operator's configuration directory, which is the
one irreversible act in this installer. It therefore deletes only a file that *says* this
project wrote it: a file standing at the same path without this marker is somebody else's, and
failing to remove ours is recoverable in a way deleting theirs is not -- the same asymmetry
`_is_our_group` is built on.
"""

_SOURCE = """// remote-agents activity plugin for OpenCode -- GENERATED FILE, do not edit.
//
// Written by `remote-agents install-agent-hooks --provider opencode`, and deleted by the same
// command with `--remove`. Editing it by hand will not survive a reinstall; the source of truth
// is `src/remote_agents/adapters/agents/opencode/plugin.py` in that project.
//
// The v1 handler reads four of OpenCode's event types and only the fields
// docs/acceptance-2026-09-06-opencode-activity.md licenses:
//
//   session.idle      the occurrence, and properties.sessionID -- OpenCode's own session id;
//                     nothing at all for a sub-agent's session
//   session.created,  properties.info.id and .parentID, only to know a sub-agent's session;
//   session.updated   nothing is delivered
//   permission.asked  properties.permission, the tool class, and nothing else
//
// It never names a permission's `patterns`, `metadata`, `always`, `tool` or `id` (the only id
// it reads is a session's, info.id). Two of those hold the literal command the owner is being
// asked to approve. Every other event type returns before
// anything is read.
//
// Nothing here can fail the session it runs in: every path is inside a try, and a spool command
// that will not start, will not accept its input, or will not finish in time costs one activity
// record and nothing else.

import { spawn, spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import {
  closeSync, fchmodSync, lstatSync, mkdirSync, openSync, readFileSync, renameSync, rmSync,
  writeSync,
} from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const COMMAND = %(command)s;
const SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID";
const WAIT_MILLISECONDS = %(wait)d;

// The shape the spool accepts as an id (`safe_session_id`). Anything else is dropped here, so a
// malformed id costs the mark and never the finished record.
const SESSION_TOKEN = /^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$/;

// Sub-agent sessions, by id. OpenCode announces each with `info.parentID`; their idle is not
// the managed session finishing, and their id is not the conversation a restart resumes.
const children = new Set();

function licensed(event) {
  const type = event && event.type;
  if (type === "session.created" || type === "session.updated") {
    // Only `info.id` and `info.parentID` are read, to know a child; nothing is delivered.
    const info = event.properties && event.properties.info;
    if (info && typeof info.id === "string" && typeof info.parentID === "string") {
      children.add(info.id);
    }
    return null;
  }
  if (type === "session.idle") {
    // OpenCode's own id for the session that went idle: the handle a restart resumes it by
    // (`opencode --session <id>`). The spool keeps it in the conversation mark and nowhere else.
    const properties = event.properties;
    const session = properties && properties.sessionID;
    if (typeof session === "string" && children.has(session)) return null;
    return typeof session === "string" && SESSION_TOKEN.test(session)
      ? { hook_event_name: "session.idle", session_id: session }
      : { hook_event_name: "session.idle" };
  }
  if (type === "permission.asked") {
    const properties = event.properties;
    const permission = properties && properties.permission;
    // A non-string class is dropped and the wait is still reported: the measurement saw one
    // value, so an unmeasured shape must cost the ask class rather than the notification.
    return typeof permission === "string"
      ? { hook_event_name: "permission.asked", permission: permission }
      : { hook_event_name: "permission.asked" };
  }
  return null;
}

function deliver(document) {
  return new Promise((resolve) => {
    let settled = false;
    let child = null;
    const finish = () => {
      if (settled) return;
      settled = true;
      resolve();
    };
    // On expiry the child is KILLED, not merely abandoned. A spawned process keeps the host's
    // event loop alive on its own, so resolving and walking away would leave a hung spool
    // command holding OpenCode's process open -- which is the hang this bound exists to
    // prevent, arriving through the timeout that was supposed to prevent it.
    //
    // The child is deliberately NOT unref'd, which is the other half of the same point: the
    // handle keeping the loop alive is exactly what makes delivery survive `session.idle`
    // firing as OpenCode finishes. Unref'ing both it and the timer would let the process exit
    // with this promise still pending and the record never written. Only the timer is unref'd,
    // because a pending timer after a delivered record holds the loop open for nothing.
    const timer = setTimeout(() => {
      try {
        if (child !== null) {
          child.kill();
          // Released as well as signalled. `kill()` sends SIGTERM, which a process wedged in
          // uninterruptible I/O -- a hung mount under the spool directory -- need not act on,
          // and a referenced child holds the host's event loop open whether it is dying or not.
          // An adversarial review measured it: a child ignoring SIGTERM left node alive past 20
          // seconds. Unref'ing is safe HERE and only here, because the wait has already expired
          // and the record is already given up on; doing it at spawn time would be the bug the
          // comment above warns about.
          child.unref();
        }
      } catch (error) {}
      finish();
    }, WAIT_MILLISECONDS);
    if (typeof timer.unref === "function") timer.unref();
    try {
      child = spawn(COMMAND[0], COMMAND.slice(1), { stdio: ["pipe", "ignore", "ignore"] });
    } catch (error) {
      clearTimeout(timer);
      finish();
      return;
    }
    child.on("error", () => {
      clearTimeout(timer);
      finish();
    });
    child.on("close", () => {
      clearTimeout(timer);
      finish();
    });
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(document));
  });
}

const RemoteAgentsActivity = async () => ({
  // The argument is read INSIDE the try, not destructured in the parameter list. Destructuring
  // there runs before the try is entered, so a host calling this against its own documented
  // `({ event })` signature would reject with a TypeError the catch below never sees -- which
  // is precisely the "nothing here can fail the session it runs in" claim, failing.
  event: async (input) => {
    try {
      if (!process.env[SESSION_VARIABLE]) return;
      const document = licensed(input && input.event);
      if (document === null) return;
      await deliver(document);
    } catch (error) {
      // A plugin that throws is a plugin that breaks somebody's session. One lost record is
      // always the lesser failure -- the same trade `activity_spool.spool_agent_event` makes on
      // the far side of this pipe, for the same reason.
    }
  },
});

// The roster beside the spool this file's own command writes to. Without `--activity-dir` the
// command uses the service's directory under the home, so this does too.
const named = COMMAND.indexOf("--activity-dir");
const ACTIVITY =
  named === -1 ? join(homedir(), ".local/state/remote-agents/activity") : COMMAND[named + 1];
const ROSTER = join(ACTIVITY, "identity", "opencode.json");
const ROSTER_BYTES = 262144;
const CONVERSATIONS = 256;

// The managed sessions the service lists this conversation as, if any. Read again for every
// event, because sessions come and go while a server runs. No roster, or one that cannot be
// read, names nobody. The type and size are checked first: opening a pipe would block the host.
function listed(conversation) {
  try {
    const found = lstatSync(ROSTER);
    if (!found.isFile() || found.size > ROSTER_BYTES) return [];
    return JSON.parse(readFileSync(ROSTER, "utf8")).sessions.filter(
      (session) => session.conversation_id === conversation,
    );
  } catch (error) {
    return [];
  }
}

function managed(conversation) {
  return listed(conversation).length > 0;
}

// A shared service loads this file several times in one process, and every copy sees every event.
// They share this, so one copy sends each: a send blocks the service, and everybody on it.
const SENT_EVENTS = 1024;
const SENT = (globalThis[Symbol.for("remote-agents.activity.sent")] ??= new Set());

// What the sessions of this process left running (docs/acceptance-paused-turns-opencode.md).
// Shared too: a copy loaded late never heard a running job start, and may be the first to hear
// its turn end. Ids, kinds and nothing else of a job. All bounded, the oldest dropped.
//   seen     the events already counted here, so a slow copy does not count one again
//   jobs     each running job: its session, what it counts as, and the session of its helper
//   helpers  each helper's session: its parent, and until when it is at work
//   paused   each managed session last told as paused, and the event that told it
//   copies   how many copies are loaded
const JOB = "experimental.job.updated";
const SETTLE_MILLISECONDS = %(settle)d;
const WORK_ENTRIES = 1024;
const WORK = (globalThis[Symbol.for("remote-agents.activity.work")] ??= {
  seen: new Set(), jobs: new Map(), helpers: new Map(), paused: new Map(), copies: 0,
});

// What the sessions do now (docs/acceptance-opencode-live-steps.md). Shared as WORK is, so one
// copy writes for all, and bounded the same way.
//   seen     the events already followed here
//   running  each session whose own turn runs
//   names    each call's tool, until the call ends: only its first event says it
//   open     each call that has begun and not ended: its session, and the step it is
const STEPS_FOLDER = join(ACTIVITY, %(steps)s);
const OWNERS = join(ACTIVITY, %(owners)s);
const STEP_CHARACTERS = %(characters)d;
const STEPS = (globalThis[Symbol.for("remote-agents.activity.steps")] ??= {
  seen: new Set(), running: new Map(), names: new Map(), open: new Map(),
});

// Which of these sessions the conversation is now, by the rule the spool has: a resume shares a
// conversation, and the service records its owner. With none recorded, two are nobody.
function ownerOf(conversation, sessions) {
  let owner;
  try {
    const file = join(OWNERS, conversation);
    const found = lstatSync(file);
    if (found.isFile() && found.size <= 128) owner = readFileSync(file, "utf8");
  } catch (error) {}
  if (owner !== undefined && SESSION_TOKEN.test(owner)) {
    return sessions.find((session) => session === owner);
  }
  return sessions.length === 1 ? sessions[0] : undefined;
}

// Replace the step a page reads for this conversation, or remove it from every session that had
// it. Through a file of its own name, so that no reader finds half of one. Never through a link in
// the folder's place.
function showStep(conversation, step) {
  const sessions = listed(conversation)
    .map((session) => session.session_id)
    .filter((session) => typeof session === "string" && SESSION_TOKEN.test(session));
  const owner = step === null ? undefined : ownerOf(conversation, sessions);
  if (step === null ? sessions.length === 0 : owner === undefined) return;
  const next = join(STEPS_FOLDER, `.pending-${randomUUID()}`);
  try {
    if (step !== null) {
      try { mkdirSync(STEPS_FOLDER, { mode: 0o700 }); } catch (error) {}
    }
    if (!lstatSync(STEPS_FOLDER).isDirectory()) return;
    if (step === null) {
      for (const session of sessions) rmSync(join(STEPS_FOLDER, session), { force: true });
      return;
    }
    const descriptor = openSync(next, "wx", 0o600);
    try {
      fchmodSync(descriptor, 0o600);
      writeSync(descriptor, JSON.stringify({ step }));
    } finally {
      closeSync(descriptor);
    }
    renameSync(next, join(STEPS_FOLDER, owner));
  } catch (error) {
    try { rmSync(next, { force: true }); } catch (failed) {}
  }
}

function keep(map, key, value, most) {
  map.delete(key);
  map.set(key, value);
  if (map.size > most) map.delete(map.keys().next().value);
}

// A session, the session it helps, and so on up.
function lineOf(session) {
  const line = [];
  for (let at = session; at !== undefined && !line.includes(at); ) {
    line.push(at);
    const helper = WORK.helpers.get(at);
    at = helper && helper.parent;
  }
  return line;
}

// How much runs for a session, its helpers' work included, or null for nothing. A helper counts by
// its job, and without one while its own turn runs: a shell it left running wakes it, and only then
// it wakes its parent. `owed` counts a helper about to be woken as well.
function running(root, owed) {
  const counts = { shells: 0, helpers: 0, other: 0 };
  const counted = new Set();
  for (const job of WORK.jobs.values()) {
    if (!lineOf(job.session).includes(root)) continue;
    counts[job.counts] += 1;
    counted.add(job.helper);
  }
  for (const [session, helper] of WORK.helpers) {
    const busy = helper.until === Infinity || (owed && helper.until > performance.now());
    if (busy && session !== root && !counted.has(session) && lineOf(session).includes(root)) {
      counts.helpers += 1;
    }
  }
  return counts.shells + counts.helpers + counts.other === 0 ? null : counts;
}

// This session was handed a result, which wakes it unless its turn runs and reads it there.
function owe(session) {
  const helper = WORK.helpers.get(session);
  if (helper && helper.until !== Infinity) {
    helper.until = performance.now() + SETTLE_MILLISECONDS;
  }
}

export default {
  id: "remote-agents.activity",
  server: RemoteAgentsActivity,
  setup(ctx) {
    const controller = new AbortController();
    // Turn edges, the ask, and the form. Measured 2026-12-14 on 2.5.1
    // (`docs/acceptance-2026-12-14-opencode-events.md`): `execution.started` and `succeeded`
    // delimit one turn, `interrupted` and `failed` end one without a completion, a permission
    // ask names its action class and carries the command in `resources[0]`, and a form ask
    // carries typed fields. Each record keeps the event's own wire name: the licence admits
    // installed names, so normalizing here would deliver a name nothing admits.
    const types = [
      "session.execution.started",
      "session.execution.succeeded",
      "session.execution.interrupted",
      "session.execution.failed",
      "session.text.ended",
      "permission.asked",
      "form.created",
      "session.model.selected",
      // An older server ignores a name it does not know and sends the rest (measured).
      JOB,
      "session.tool.input.started",
      "session.tool.called",
      "session.tool.success",
      "session.tool.failed",
    ];
    const beganAt = (event) =>
      Number.isSafeInteger(event.created) ? event.created : Date.now();
    // One turn per conversation: whether it ended, and the last text it wrote. A replay of the
    // terminal event must not deliver the same completion twice; the next start re-arms it,
    // even when two turns have identical final text. The text is held in memory for the record
    // that ends the turn. Measured 2026-12-16 on 2.5.1: `session.text.ended` carries the whole
    // answer in `text`, and it arrives before `session.execution.succeeded`. Reading the
    // session's messages instead needed a request the private server would answer only if it
    // outlived the turn's end -- in a headless run it does not, and the words were lost.
    // Bounded, the least recently used dropped: a shared server can run for weeks.
    const turns = new Map();
    const turnOf = (root) => {
      const turn = turns.get(root) || { ended: false, words: "" };
      turns.delete(root);
      turns.set(root, turn);
      if (turns.size > CONVERSATIONS) turns.delete(turns.keys().next().value);
      return turn;
    };
    const recordFor = (event, root, turn) => {
      const data = event.data;
      // The event's own wire name is the record's name. Normalizing here would put a name in
      // the record that no installed event delivers, which the provider contract refuses --
      // and rightly, since that is how a rename silently stops being admitted.
      if (event.type === "session.execution.started") {
        turn.ended = false;
        turn.words = "";
        return {hook_event_name: "session.execution.started", session_id: root};
      }
      if (event.type === "session.text.ended") {
        // Held, never sent: this event is not a record by itself, and the spool admits no name
        // for it. Bounded so a runaway answer costs a truncated string, not the process.
        if (typeof data.text === "string") turn.words = data.text.slice(0, 4096);
        return null;
      }
      if (event.type === "session.execution.succeeded" ||
          event.type === "session.execution.interrupted" ||
          event.type === "session.execution.failed") {
        if (turn.ended) return null;
        turn.ended = true;
        const words = turn.words;
        turn.words = "";
        if (event.type === "session.execution.succeeded") {
          // Only a succeeded turn carries words, and only the ones its own turn wrote.
          const record = {hook_event_name: "session.execution.succeeded", session_id: root};
          if (words !== "") record.detail = words;
          // With work still running the turn has paused, and a later one is the finish.
          const work = running(root, true);
          if (work !== null) record.background = work;
          return record;
        }
      }
      if (event.type === "session.execution.interrupted") {
        return {hook_event_name: "session.execution.interrupted", session_id: root};
      }
      if (event.type === "session.execution.failed") {
        return {hook_event_name: "session.execution.failed", session_id: root};
      }
      if (event.type === "permission.asked") {
        // `resources[0]` is the command the owner is being asked about; the class stays in
        // `permission` and is never rendered by the spool. Nothing else on the ask is read.
        const resources = data.resources;
        const detail =
          Array.isArray(resources) && typeof resources[0] === "string" ? resources[0] : undefined;
        return typeof data.action === "string"
          ? {hook_event_name: "permission.asked", session_id: root, permission: data.action, detail}
          : {hook_event_name: "permission.asked", session_id: root, detail};
      }
      if (event.type === "session.model.selected") {
        // The names of the two models, and of their providers where that changed: the same
        // model of another provider is another bill. It also fires when only the effort changed.
        const now = data.model;
        const before = data.previous;
        if (!now || typeof now.id !== "string") return null;
        if (!before || typeof before.id !== "string") {
          return {hook_event_name: "session.model.selected", session_id: root, detail: now.id};
        }
        const moved = before.providerID !== now.providerID;
        if (!moved && before.id === now.id) return null;
        const name = (model) => (moved ? `${model.providerID}/${model.id}` : model.id);
        return {
          hook_event_name: "session.model.selected", session_id: root,
          detail: `${name(before)} \\u2192 ${name(now)}`,
        };
      }
      // `form.created`: the first field's description, else its title. The options are a menu
      // and stay out, exactly as an `AskUserQuestion`'s options do for Claude.
      const form = data.form;
      const fields = form && Array.isArray(form.fields) ? form.fields : [];
      const first = fields[0] || {};
      const detail =
        typeof first.description === "string" && first.description
          ? first.description
          : typeof first.title === "string"
            ? first.title
            : undefined;
      return {hook_event_name: "form.created", session_id: root, detail};
    };
    // Where each event names its session. A form puts it one level down, inside `form`, and a job
    // inside `info`; every other admitted event carries it at the top. Measured 2026-12-14 and
    // 2026-12-31.
    const sessionOf = (event) => {
      const data = event.data;
      if (!data) return undefined;
      if (event.type === "form.created") return data.form && data.form.sessionID;
      if (event.type === JOB) return data.info && data.info.sessionID;
      return data.sessionID;
    };
    const send = (record) => {
      // The private server terminates async children as soon as a headless turn ends.
      // Complete this small local write before yielding that final event back to it.
      spawnSync(COMMAND[0], COMMAND.slice(1), {
        input: JSON.stringify(record), stdio: ["pipe", "ignore", "ignore"],
        timeout: WAIT_MILLISECONDS, killSignal: "SIGKILL",
      });
    };
    const followJob = (info, session, at) => {
      if (typeof info.id !== "string" || !SESSION_TOKEN.test(info.id)) return;
      const helper =
        typeof info.childSessionID === "string" && SESSION_TOKEN.test(info.childSessionID)
          ? info.childSessionID
          : undefined;
      if (helper !== undefined) {
        const known = WORK.helpers.get(helper);
        const until = known && info.status === "running" ? known.until : 0;
        keep(WORK.helpers, helper, { parent: session, until }, WORK_ENTRIES);
      }
      if (info.status === "running") {
        // An ended id may come back: a helper used again has the same one.
        const counts =
          info.kind === "shell" ? "shells" : info.kind === "subagent" ? "helpers" : "other";
        const since = WORK.jobs.get(info.id)?.since ?? at;
        keep(WORK.jobs, info.id, { session, counts, helper, since }, WORK_ENTRIES);
        return;
      }
      // Any other status is an end, a new one too: a job kept for good would hold back every
      // later finish. A foreground command sends its end and never `running`.
      WORK.jobs.delete(info.id);
      owe(session);
    };
    const followTurn = (type, session) => {
      const helper = WORK.helpers.get(session);
      if (type === "session.execution.started") {
        WORK.paused.delete(session);
        if (helper) helper.until = Infinity;
      } else if (helper && type.startsWith("session.execution.")) {
        helper.until = 0;
        owe(helper.parent);
      }
    };
    // The end of the work is told when nothing has run or started for a paused session since its
    // last work ended. Every copy waits, so one that unloads does not take the finish with it, and
    // the first to wake tells it.
    const waits = new Map();
    const settle = (root) => {
      clearTimeout(waits.get(root));
      const timer = setTimeout(() => {
        waits.delete(root);
        try {
          const told = WORK.paused.get(root);
          if (told === undefined || controller.signal.aborted || running(root, false)) return;
          WORK.paused.delete(root);
          if (!managed(root)) return;
          // This project's own event: OpenCode has none for it.
          const record = {hook_event_name: "remote-agents.work.ended", session_id: root};
          if (told !== null) record.event_id = `${told}-ended`;
          send(record);
        } catch (error) {}
      }, SETTLE_MILLISECONDS);
      if (typeof timer.unref === "function") timer.unref();
      waits.set(root, timer);
    };
    // Every session's events, on the roster or not: a helper is on none.
    const follow = (event, session) => {
      if (event.type !== JOB && !event.type.startsWith("session.execution.")) return;
      if (!WORK.seen.has(event.id)) {
        if (typeof event.id === "string" && SESSION_TOKEN.test(event.id)) {
          WORK.seen.add(event.id);
          if (WORK.seen.size > SENT_EVENTS) WORK.seen.delete(WORK.seen.values().next().value);
        }
        if (event.type === JOB) followJob(event.data.info, session, beganAt(event));
        else followTurn(event.type, session);
      }
      for (const root of lineOf(session)) if (WORK.paused.has(root)) settle(root);
    };
    const oneLine = (said) => {
      if (typeof said !== "string") return "";
      const line = said.slice(0, 4096).replace(/\\s+/g, " ").trim();
      return line.length > STEP_CHARACTERS ? `${line.slice(0, STEP_CHARACTERS - 1)}\u2026` : line;
    };
    // The first file a patch names, and how many more. A line of a file's own has a sign or a
    // space before it, so it is never taken for one of these.
    const patchedFiles = (patch) => {
      if (typeof patch !== "string") return "";
      const files = patch.slice(0, 262144).match(/^\\*{3} (?:Add|Update|Delete) File: .+$/gm) || [];
      if (files.length === 0) return "";
      const first = files[0].slice(files[0].indexOf(": ") + 2).split("/").pop();
      return oneLine(files.length === 1 ? first : `${first} and ${files.length - 1} more`);
    };
    // A call as a step, or null for one that is none. The name and the input are the model's own
    // and unchecked: `bash` runs as `shell`, and a key may be missing.
    const doing = (name, input) => {
      const given = input || {};
      if (name === "shell" || name === "bash") {
        return { kind: "command", text: oneLine(given.command) };
      }
      if (name === "edit" || name === "write") {
        const path = given.path;
        const file = typeof path === "string" ? path.split("/").pop() : "";
        return { kind: "file", text: oneLine(file) };
      }
      if (name === "patch") return { kind: "file", text: patchedFiles(given.patchText) };
      // The call that starts a helper is over at once, while the helper works on.
      if (name === undefined || name === "subagent") return null;
      return { kind: "tool", text: name };
    };
    const stepOf = (root) => {
      let newest = null;
      for (const { session, step } of STEPS.open.values()) {
        if (newest !== null && step.began_ms < newest.began_ms) continue;
        if (lineOf(session).includes(root)) newest = step;
      }
      if (newest !== null) return newest;
      for (const { session, helper, since } of WORK.jobs.values()) {
        if (helper !== undefined && lineOf(session).includes(root)) {
          return { kind: "helper", text: "", began_ms: since, call: helper };
        }
      }
      return null;
    };
    const noteCall = (event, session) => {
      const data = event.data;
      // An id may come back in another message of the same turn.
      const call = `${session} ${data.assistantMessageID} ${data.id}`;
      if (event.type === "session.tool.input.started") {
        if (typeof data.name === "string") {
          keep(STEPS.names, call, oneLine(data.name), WORK_ENTRIES);
        }
      } else if (event.type === "session.tool.called") {
        const said = doing(STEPS.names.get(call), data.input);
        if (said === null) return;
        const step = { ...said, began_ms: beganAt(event), call: String(data.id).slice(0, 256) };
        keep(STEPS.open, call, { session, step }, WORK_ENTRIES);
      } else {
        STEPS.names.delete(call);
        STEPS.open.delete(call);
      }
    };
    const noteStep = (event, session) => {
      if (STEPS.seen.has(event.id)) return;
      if (typeof event.id === "string" && SESSION_TOKEN.test(event.id)) {
        STEPS.seen.add(event.id);
        if (STEPS.seen.size > SENT_EVENTS) STEPS.seen.delete(STEPS.seen.values().next().value);
      }
      if (event.type.startsWith("session.tool.")) {
        noteCall(event, session);
      } else if (event.type.startsWith("session.execution.")) {
        // A turn's start and its end leave no call of it, whatever was not told to end.
        for (const [call, open] of STEPS.open) {
          if (open.session === session) STEPS.open.delete(call);
        }
        if (event.type === "session.execution.started") {
          keep(STEPS.running, session, true, CONVERSATIONS);
        } else {
          STEPS.running.delete(session);
          showStep(session, null);
        }
      } else if (event.type !== JOB) {
        return;
      }
      for (const root of lineOf(session)) if (STEPS.running.has(root)) showStep(root, stepOf(root));
    };
    const consume = async () => {
      for await (const event of ctx.event.subscribe({types, signal: controller.signal})) {
        if (!types.includes(event.type)) continue;
        const root = sessionOf(event);
        if (typeof root !== "string" || !SESSION_TOKEN.test(root)) continue;
        follow(event, root);
        try {
          noteStep(event, root);
        } catch (error) {}  // a step that is not shown, and never a turn that is not told
        if (event.type === JOB || event.type.startsWith("session.tool.")) continue;
        if (!managed(root)) continue;
        const record = recordFor(event, root, turnOf(root));
        if (record === null) continue;
        // The provider's own id for this event, the same in every copy of this file that saw it.
        if (typeof event.id === "string" && SESSION_TOKEN.test(event.id)) {
          if (SENT.has(event.id)) continue;
          SENT.add(event.id);
          if (SENT.size > SENT_EVENTS) SENT.delete(SENT.values().next().value);
          record.event_id = event.id;
        }
        if (record.background) {
          keep(WORK.paused, root, record.event_id ?? null, CONVERSATIONS);
          settle(root);
        }
        send(record);
      }
    };
    WORK.copies += 1;
    const consumed = consume().catch(() => {});
    return () => {
      if (!controller.signal.aborted) {
        controller.abort();
        for (const timer of waits.values()) clearTimeout(timer);
        WORK.copies -= 1;
        // With no copy left to hear a job end, one kept here would hold back every later finish.
        if (WORK.copies === 0) {
          WORK.jobs.clear();
          WORK.helpers.clear();
          for (const root of STEPS.running.keys()) showStep(root, null);
          for (const kept of [STEPS.running, STEPS.names, STEPS.open]) kept.clear();
        }
      }
      return consumed;
    };
  },
};

"""


def plugin_source(command: list[str]) -> str:
    """Render the plugin, with the spool command embedded as an argv array.

    An argv array rather than a shell string: this is spawned without a shell, so a path holding
    a space is a path and never two arguments, and nothing in the operator's environment gets a
    chance to re-split it. `json.dumps` is the escaping, which is exactly right here because
    JSON string literals are JavaScript string literals.
    """
    return _SOURCE % {
        "command": json.dumps(command),
        "wait": _WAIT_MILLISECONDS,
        "settle": _SETTLE_MILLISECONDS,
        "steps": json.dumps(STEPS_DIRECTORY),
        "owners": json.dumps(CONVERSATION_OWNERS_DIRECTORY),
        "characters": MAXIMUM_STEP_CHARACTERS,
    }


def rendered_by_this_build(text: str) -> bool:
    """Whether `text` is exactly what this build renders around the command it embeds.

    An installed plugin embeds the spool command the installer chose, so it is compared with
    `plugin_source` of that same command: any other difference means another build wrote it,
    and its host needs `install-agent-hooks` again. Text with no readable command is not ours.
    """
    command = embedded_command(text)
    return command is not None and plugin_source(command) == text
