/**
 * plan-continue — keeps an OpenCode plan run going past an early end of turn. The OpenCode
 * counterpart of the Codex and Grok `Stop` hooks (hooks/plan-continue.sh there).
 *
 * OpenCode has no Stop hook a plugin can answer with "block". It has `experimental.idle`, a
 * session hook the runtime calls when a turn ends between turns; a message the plugin then
 * admits with `ctx.session.synthetic` is answered in the same execution (probed on 2.6.4:
 * scripts/probes/opencode-idle-probe.py). So the hook can only add input, never veto: the
 * turn has already ended when it runs.
 *
 * The decision is core's: hooks/plan_continue_classify.py, shipped unchanged beside this
 * package's hooks. `--inputs` finds the repo root and reads the run state with its hardened
 * reader; the classifier then answers block (with the reason to send) or allow. An owned run
 * that is `working` or `repairing` continues, and so does a finished one when all that is left
 * is its master's close-out; a recorded stop (set-blocker), any other finished run,
 * no run or stale state does not. This adapter adds only what OpenCode knows and the script
 * cannot:
 *   - it is on unless the server was started with OPENCODE_PLAN_CONTINUE=0 (or off,
 *     false, no). (Codex's and
 *     Grok's switches are opt-in: there the hook refuses a stop, here it only adds input);
 *   - only the session executing the run is continued. OPENCODE_PLAN_CONTINUE is the
 *     server's, and one OpenCode server hosts many sessions, so the hook watches the `shell`
 *     tool: the session that last changed the run's state is recorded as the run's driver in
 *     the run's .claude/, and its idle alone is continued. What counts is what the command
 *     printed, not its text: plan-state.py's receipt with the run's id, or the path
 *     handoff-envelope.py accept wrote. A `--help`, a refused write or a search for those
 *     words prints neither. A successor that adopts a handoff takes the run over with its
 *     first write, whether or not the predecessor is still alive;
 *   - the run may be in another worktree than the session's folder: the write names it
 *     (`--repo`, or its id among the repo's worktrees), and after a server restart it is the
 *     worktree whose driver record names the session, the newest that holds;
 *   - a subagent's session (one with a parentID), a turn with background work pending or not
 *     reported, and a session whose last message is not the assistant's (the owner already
 *     wrote again, checked once more just before admitting) are never continued;
 *   - an interrupted turn is never continued: OpenCode 2.6.4 records Esc as the last assistant
 *     message's `error` (`{"type": "aborted"}`, seen in the TUI at the Stage 2 gate's demo),
 *     and any turn ending in an `error` or `finish: "error"` is left to the owner;
 *   - the no-progress cap, OPENCODE_PLAN_CONTINUE_MAX continuations (default 25, as Codex)
 *     at one position of the run (the classifier's counter key), counted per session in the
 *     repo's .claude/, so a server restart does not reset it.
 *
 * On a legacy state file (no schema_version) the classifier continues only a turn that ends
 * on a promise or an approval question, where the Codex fork continues every stop: OpenCode
 * hands the hook the turn's last message, so the classifier's own reading applies.
 *
 * It FAILS OPEN: no driver record, a missing or crashing classifier, a count that cannot be
 * stored, or any error of its own admits nothing, and the hook never throws. (An unreadable
 * count file counts from 0; the cap still bounds the run from there.)
 *
 * Erasable TypeScript only, as index.ts.
 */
import { execFile, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { closeSync, constants, existsSync, openSync, readSync, statSync, writeSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_HOOKS = fileURLToPath(new URL("../hooks/", import.meta.url));
const DEFAULT_MAX = "25";

export type ContinueOptions = {
  hooksDir?: string;
  timeoutMs?: number;
  env?: Record<string, string | undefined>;
};

/** Runs `python3 <script> [args]` with `input` on stdin; resolves to its JSON object or null. */
function runPython(script: string, args: string[], input: unknown, timeoutMs: number): Promise<any> {
  return new Promise((done) => {
    let out = "";
    let settled = false;
    const finish = (code: number | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (code !== 0) return done(null);
      try {
        const v = JSON.parse(out);
        done(v && typeof v === "object" && !Array.isArray(v) ? v : null);
      } catch {
        done(null);
      }
    };
    let child: ReturnType<typeof spawn>;
    try {
      child = spawn("python3", ["-I", script, ...args], { stdio: ["pipe", "pipe", "ignore"] });
    } catch {
      done(null);
      return;
    }
    const timer = setTimeout(() => {
      try { child.kill("SIGKILL"); } catch { /* already gone */ }
      finish(null);
    }, timeoutMs);
    child.on("error", () => finish(null));
    child.stdout?.on("data", (b: Buffer) => { out += b.toString("utf8"); });
    child.on("close", (code: number | null) => finish(code));
    child.stdin?.on("error", () => { /* the script may exit before reading it all */ });
    try {
      child.stdin?.end(JSON.stringify(input));
    } catch {
      /* the close handler still settles */
    }
  });
}

const counterPath = (root: string, sessionID: string): string =>
  join(root, ".claude", `opencode-plan-continue-${createHash("sha1").update(`${sessionID}|${root}`).digest("hex").slice(0, 16)}.json`);

/** The JSON object at `path`, or undefined when absent or unreadable. */
function readJson(path: string): any {
  let fd: number | undefined;
  try {
    fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW);
    const buf = Buffer.alloc(4096);
    const n = readSync(fd, buf, 0, buf.length, 0);
    const v = JSON.parse(buf.subarray(0, n).toString("utf8"));
    return v && typeof v === "object" ? v : undefined;
  } catch {
    return undefined;
  } finally {
    if (fd !== undefined) try { closeSync(fd); } catch { /* closed */ }
  }
}

/** The continuations already admitted at `key` in this session; 0 when none or unreadable. */
function readCount(path: string, key: string): number {
  const prev = readJson(path);
  return prev?.key === key && Number.isInteger(prev?.count) && prev.count >= 0 ? prev.count : 0;
}

const driverPath = (root: string): string => join(root, ".claude", "opencode-plan-continue-driver.json");

/** Stores `value` as JSON; false when it cannot. */
function writeJson(path: string, value: unknown): boolean {
  let fd: number | undefined;
  try {
    // O_NOFOLLOW: a link planted at the path must not redirect the write.
    fd = openSync(path, constants.O_WRONLY | constants.O_CREAT | constants.O_TRUNC | constants.O_NOFOLLOW, 0o600);
    writeSync(fd, JSON.stringify(value));
    return true;
  } catch {
    return false;
  } finally {
    if (fd !== undefined) try { closeSync(fd); } catch { /* closed */ }
  }
}

/** A shell command that may write the run's state: plan-state.py's writes, or accept. */
const STATE_WRITE = /\bplan-state\.py\b[^|;&\n]*?\s(?:init|transition|begin-round|record-verification|complete-round|authorize|set-blocker|strategy-review|migrate|finish|recover|resolve-recovery)\b/;
const ACCEPT = /\bhandoff-envelope\.py\b[^|;&\n]*?\saccept\b/;
/** The path of the outcome accept wrote, which it prints. */
const ACCEPTED = /^(.*)\/\.claude\/handoffs\/[^/\n]+\.accepted\.json$/gm;

/** The paths `command` gives as `--<name>`, the last first; one with a variable in it is not
 *  known here. */
const pathArgs = (command: string, name: string): string[] =>
  [...command.matchAll(new RegExp(`(?<=\\s)--${name}[= ]\\s*(?:"([^"$\`]+)"|'([^']+)'|([^\\s"'$\`;|&]+))`, "g"))]
    .map((m) => m[1] ?? m[2] ?? m[3]).reverse();

/** The run id in a plan-state.py receipt, which is a line of its own. `show` prints stored
 *  receipts too, inside a larger object: only the line's own keys count. */
function receiptRun(line: string): string | undefined {
  if (!line.startsWith("{") || !line.includes('"operation_id"')) return undefined;
  try {
    const r = JSON.parse(line);
    return r.status === "ok" && typeof r.operation === "string" && typeof r.operation_id === "string"
      && Number.isInteger(r.revision) && typeof r.run_id === "string" && r.run_id ? r.run_id : undefined;
  } catch {
    return undefined;
  }
}

/** What a finished shell call wrote: the run's id, or for an accepted handoff the folders
 *  its run may be in. */
export function wroteRun(event: any): { run: string } | { places: string[] } | undefined {
  if (typeof event?.input?.command !== "string") return undefined;
  const command = event.input.command.replace(/\\\r?\n/g, " ");
  const content = event.result?.content;
  const text = typeof content === "string" ? content
    : Array.isArray(content) ? content.map((p: any) => (typeof p?.text === "string" ? p.text : "")).join("\n") : "";
  const run = STATE_WRITE.test(command) ? text.split("\n").map(receiptRun).findLast(Boolean) : undefined;
  if (run) return { run };
  const from = ACCEPT.test(command) ? [...text.matchAll(ACCEPTED)].at(-1)?.[1] : undefined;
  if (from === undefined) return undefined;
  // The outcome lies where the handoff was written. With --handoff-root that is the
  // predecessor's folder, and the run taken over is the one in --root. accept prints no run
  // id to check a guess against, so a --root that is no plain absolute path records nothing:
  // the session's next write does.
  const accept = command.slice(command.search(ACCEPT)).split(/[|;&\n]/)[0];
  if (!/\s--handoff-root\b/.test(accept)) return { places: [from || "/"] };
  return { places: pathArgs(accept, "root").filter((p) => p.startsWith("/")).slice(0, 1) };
}

/** Every worktree of `folder`'s repo that holds a run state, `folder`'s own among them. */
function worktrees(folder: string): Promise<string[]> {
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("GIT_")));
  return new Promise((done) => {
    try {
      execFile("git", ["-C", folder, "worktree", "list", "--porcelain"], { env, timeout: 10000 }, (err, out) =>
        done(err ? [] : String(out).split("\n").filter((l) => l.startsWith("worktree ")).map((l) => l.slice(9))
          .filter((w) => existsSync(join(w, ".claude", "plan-progress.json")))));
    } catch {
      done([]);
    }
  });
}

/** The root, state and counter key of the run at `cwd`, or undefined. */
async function runAt(cwd: string, opts: ContinueOptions): Promise<any> {
  const inputs = await runPython(resolve(opts.hooksDir ?? DEFAULT_HOOKS, "plan_continue_classify.py"), ["--inputs"],
    { cwd, max: (opts.env ?? process.env).OPENCODE_PLAN_CONTINUE_MAX ?? DEFAULT_MAX }, opts.timeoutMs ?? 30000);
  return inputs && typeof inputs.root === "string" && inputs.state ? inputs : undefined;
}

// Where each session of this server last wrote a run: it may be in another repo.
const roots = new Map<string, string>();
const ROOTS_MAX = 256;

/** Records the session that ran `event`'s command as the driver of the run it wrote. */
export async function recordDriver(ctx: any, event: any, opts: ContinueOptions = {}): Promise<void> {
  if (event?.tool !== "shell" || event?.status !== "completed") return;
  const wrote = wroteRun(event);
  const sessionID = event.sessionID;
  if (!wrote || typeof sessionID !== "string" || !sessionID) return;
  const session = await ctx.session.get({ sessionID });
  if (!session || typeof session !== "object" || session.parentID) return;
  const base = session.location?.directory ?? ctx?.location?.directory;
  if (typeof base !== "string" || !base) return;
  const workdir = event.input.workdir;
  const cwd = typeof workdir === "string" && workdir ? resolve(base, workdir) : base;
  const run = "run" in wrote ? wrote.run : undefined;
  const named = "run" in wrote ? pathArgs(event.input.command, "repo") : wrote.places;
  let found: any;
  const tried = new Set<string>();
  const look = async (places: string[]): Promise<void> => {
    for (const place of places) {
      if (found || tried.has(place)) continue;
      tried.add(place);
      const at = await runAt(place, opts);
      if (at && (run === undefined || at.state.run_id === run)) found = at;
    }
  };
  await look([...named.map((p: string) => resolve(cwd, p)), ...(run === undefined ? [] : [cwd])]);
  if (!found && run !== undefined) await look(await worktrees(cwd));
  if (!found || !writeJson(driverPath(found.root), { run: runOf(found.state), session: sessionID })) return;
  roots.delete(sessionID);
  roots.set(sessionID, found.root);
  while (roots.size > ROOTS_MAX) roots.delete(roots.keys().next().value as string);
}

/** Keeps the driver record. The run card reads it too, so it does not hang on the switch. */
export function createRunDriver(opts: ContinueOptions = {}) {
  return async (ctx: any): Promise<void> => {
    await ctx.tool.hook("execute.after", async (event: any): Promise<void> => {
      try {
        await recordDriver(ctx, event, opts);
      } catch {
        // records nothing; the command's result is never touched
      }
    });
  };
}

/** The run `session` drives, as runAt() gives it, or undefined: where it last wrote one, else
 *  the worktree of its folder's repo with the newest driver record that names it and holds. */
export async function drivenRun(ctx: any, session: any, sessionID: string, opts: ContinueOptions = {}): Promise<any> {
  if (!session || typeof session !== "object" || session.parentID) return undefined;
  const known = roots.get(sessionID);
  let places = known === undefined ? [] : [known];
  if (known === undefined) {
    const folder = session.location?.directory ?? ctx?.location?.directory;
    if (typeof folder !== "string" || !folder) return undefined;
    const written = (w: string): number => { try { return statSync(driverPath(w)).mtimeMs; } catch { return 0; } };
    places = (await worktrees(folder)).filter((w) => readJson(driverPath(w))?.session === sessionID)
      .sort((a, b) => written(b) - written(a));
  }
  for (const place of places) {
    const run = await runAt(place, opts);
    const driver = run && readJson(driverPath(run.root));
    if (driver?.session === sessionID && driver.run === runOf(run.state)) return run;
  }
  return undefined;
}

const runOf = (state: any): string => String(state?.run_id ?? state?.plan ?? "");

const sameMessage = (a: any, b: any): boolean =>
  !!a && !!b && (a.id !== undefined || b.id !== undefined
    ? a.id === b.id
    : JSON.stringify(a.time ?? null) === JSON.stringify(b.time ?? null));

/** The session's last message when it is the assistant's: the turn that just ended. */
const lastAssistant = (messages: unknown): any => {
  if (!Array.isArray(messages) || messages.length === 0) return undefined;
  const m = messages[messages.length - 1];
  return m && typeof m === "object" && (m as any).type === "assistant" ? m : undefined;
};

const textOf = (m: any): string =>
  Array.isArray(m?.content)
    ? m.content.filter((p: any) => p?.type === "text" && typeof p.text === "string").map((p: any) => p.text).join("\n")
    : "";

/** What to admit after this turn end: the classifier's reason, or "" for nothing. */
export async function continuation(ctx: any, event: any, opts: ContinueOptions = {}): Promise<string> {
  const sessionID = event?.sessionID;
  if (typeof sessionID !== "string" || !sessionID) return "";
  if (!Array.isArray(event?.background) || event.background.length > 0) return "";
  const session = await ctx.session.get({ sessionID });
  if (!session || typeof session !== "object" || session.parentID) return "";
  const last = lastAssistant(await ctx.session.context({ sessionID }));
  if (!last || last.error || last.finish === "error") return "";
  const inputs = await drivenRun(ctx, session, sessionID, opts);
  if (!inputs || typeof inputs.key !== "string") return "";
  const path = counterPath(inputs.root, sessionID);
  const count = readCount(path, inputs.key);
  const result = await runPython(resolve(opts.hooksDir ?? DEFAULT_HOOKS, "plan_continue_classify.py"), [], {
    state: inputs.state, last_text: textOf(last) || ".", count, max: inputs.max, check_updated: true,
  }, opts.timeoutMs ?? 30000);
  if (!result || result.decision !== "block" || typeof result.reason !== "string" || !result.reason) return "";
  // The owner may have written while the classifier ran: admit only over the same last turn.
  if (!sameMessage(lastAssistant(await ctx.session.context({ sessionID })), last)) return "";
  // A count that cannot be stored leaves no loop guard: admit nothing.
  if (!writeJson(path, { key: inputs.key, count: count + 1 })) return "";
  return result.reason;
}

export function createPlanContinue(opts: ContinueOptions = {}) {
  return async (ctx: any): Promise<void> => {
    if (/^\s*(?:0|off|false|no)\s*$/i.test((opts.env ?? process.env).OPENCODE_PLAN_CONTINUE ?? "")) return;
    await ctx.session.hook("experimental.idle", async (event: any): Promise<void> => {
      try {
        const reason = await continuation(ctx, event, opts);
        if (reason) {
          await ctx.session.synthetic({ sessionID: event.sessionID, text: reason,
                                        metadata: { source: "plan-continue" } });
        }
      } catch {
        // fail open: the turn stays ended
      }
    });
  };
}
