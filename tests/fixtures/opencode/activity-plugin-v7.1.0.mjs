// remote-agents activity plugin for OpenCode -- GENERATED FILE, do not edit.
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
import { lstatSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const COMMAND = ["/opt/remote-agents/bin/python", "-I", "-m", "remote_agents", "agent-event", "--provider", "opencode"];
const SESSION_VARIABLE = "REMOTE_AGENTS_SESSION_ID";
const WAIT_MILLISECONDS = 5000;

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
const ROSTER = join(
  named === -1 ? join(homedir(), ".local/state/remote-agents/activity") : COMMAND[named + 1],
  "identity", "opencode.json",
);
const ROSTER_BYTES = 262144;
const CONVERSATIONS = 256;

// Whether the service lists this conversation as a managed session's. Read again for every
// event, because sessions come and go while a server runs. No roster, or one that cannot be
// read, names nobody. The type and size are checked first: opening a pipe would block the host.
function managed(conversation) {
  try {
    const found = lstatSync(ROSTER);
    if (!found.isFile() || found.size > ROSTER_BYTES) return false;
    return JSON.parse(readFileSync(ROSTER, "utf8")).sessions.some(
      (session) => session.conversation_id === conversation,
    );
  } catch (error) {
    return false;
  }
}

// A shared service loads this file several times in one process, and every copy sees every event.
// They share this, so one copy sends each: a send blocks the service, and everybody on it.
const SENT_EVENTS = 1024;
const SENT = (globalThis[Symbol.for("remote-agents.activity.sent")] ??= new Set());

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
    ];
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
          return words === ""
            ? {hook_event_name: "session.execution.succeeded", session_id: root}
            : {hook_event_name: "session.execution.succeeded", session_id: root, detail: words};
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
          detail: `${name(before)} \u2192 ${name(now)}`,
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
    // Where each event names its session. A form puts it one level down, inside `form`;
    // every other admitted event carries it at the top. Measured 2026-12-14.
    const sessionOf = (event) => {
      const data = event.data;
      if (!data) return undefined;
      if (event.type === "form.created") return data.form && data.form.sessionID;
      return data.sessionID;
    };
    const consume = async () => {
      for await (const event of ctx.event.subscribe({types, signal: controller.signal})) {
        if (!types.includes(event.type)) continue;
        const root = sessionOf(event);
        if (typeof root !== "string" || !SESSION_TOKEN.test(root) || !managed(root)) continue;
        const record = recordFor(event, root, turnOf(root));
        if (record === null) continue;
        // The provider's own id for this event, the same in every copy of this file that saw it.
        if (typeof event.id === "string" && SESSION_TOKEN.test(event.id)) {
          if (SENT.has(event.id)) continue;
          SENT.add(event.id);
          if (SENT.size > SENT_EVENTS) SENT.delete(SENT.values().next().value);
          record.event_id = event.id;
        }
        // The private server terminates async children as soon as a headless turn ends.
        // Complete this small local write before yielding that final event back to it.
        spawnSync(COMMAND[0], COMMAND.slice(1), {
          input: JSON.stringify(record), stdio: ["pipe", "ignore", "ignore"],
          timeout: WAIT_MILLISECONDS, killSignal: "SIGKILL",
        });
      }
    };
    const running = consume().catch(() => {});
    return () => { controller.abort(); return running; };
  },
};

