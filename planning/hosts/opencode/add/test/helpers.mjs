// Shared fixtures for the package's node --test suites.
//
// The suites run in two places: from the sources (hosts/opencode/add/test, where the
// package root holds package.json.tmpl) and from a built package (test/ beside src/,
// hooks/ and skills/, with a rendered package.json). Either way they drive what ships:
// from the sources, the suite first builds this host into a scratch directory with
// build/build.py, so the hook scripts it runs are the host's rewritten copies, not core's.
// Each test then builds a throwaway package (the adapters' src/ beside a copy of those
// hook scripts) so the adapters resolve ../hooks/ exactly as they do when installed.
import { execFileSync } from "node:child_process";
import { copyFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const HERE = dirname(fileURLToPath(import.meta.url));
export const PKG = resolve(HERE, "..");
export const SRC = join(PKG, "src");
// A built package holds the rendered package.json; the sources hold only the template.
export const BUILT = existsSync(join(PKG, "package.json"));
// From the sources: the repo whose build/build.py builds this host.
export const REPO = BUILT ? null : resolve(PKG, "../../..");

const SCRATCH = mkdtempSync(join(tmpdir(), "oc-staged-planning-"));
process.on("exit", () => rmSync(SCRATCH, { recursive: true, force: true }));
// What the scripts under test write to the temporary folder (the bar's reader locks) goes too.
process.env.TMPDIR = SCRATCH;

function buildHost() {
  const out = join(SCRATCH, "build");
  try {
    execFileSync("python3", [join(REPO, "build", "build.py"), "--host", "opencode", "--no-lock-check",
                             "--out", out], { cwd: REPO, stdio: ["ignore", "ignore", "pipe"] });
  } catch (e) {
    throw new Error(`fixture: building the opencode host failed: ${e.stderr || e.message}`);
  }
  return out;
}
// The built package the suite drives: this one when built, else a fresh build.
export const SHIPPED = BUILT ? PKG : buildHost();
export const HOOKS = join(SHIPPED, "hooks");

for (const need of [join(HOOKS, "plan_continue_classify.py")]) {
  if (!existsSync(need)) throw new Error(`fixture: ${need} is missing; the suite cannot run`);
}

// Hermetic: no user git config, no user HOME, no inherited project dir.
process.env.HOME = join(SCRATCH, "home");
mkdirSync(process.env.HOME);
process.env.GIT_CONFIG_GLOBAL = "/dev/null";
process.env.GIT_CONFIG_NOSYSTEM = "1";
delete process.env.CLAUDE_PROJECT_DIR;

let n = 0;
export function scratch(name) {
  const d = join(SCRATCH, `${name}-${++n}`);
  mkdirSync(d, { recursive: true });
  return d;
}

/** A throwaway package: src/ copied, hooks/ copied (or replaced by `hooks`), plus `files`. */
export function makePackage({ hooks, files = {} } = {}) {
  const root = scratch("pkg");
  mkdirSync(join(root, "src"));
  for (const f of readdirSync(SRC)) copyFileSync(join(SRC, f), join(root, "src", f));
  if (hooks === undefined) {
    mkdirSync(join(root, "hooks"));
    for (const d of readdirSync(HOOKS, { withFileTypes: true })) {
      if (d.isFile()) copyFileSync(join(HOOKS, d.name), join(root, "hooks", d.name));
    }
    cpSync(join(SHIPPED, "skills/executing-plans/scripts"), join(root, "skills/executing-plans/scripts"), { recursive: true });
    for (const d of ["lib"]) if (existsSync(join(SHIPPED, d))) cpSync(join(SHIPPED, d), join(root, d), { recursive: true });
  } else if (hooks !== null) {
    mkdirSync(join(root, "hooks"));
    for (const [name, text] of Object.entries(hooks)) writeFileSync(join(root, "hooks", name), text);
  }
  for (const [rel, text] of Object.entries(files)) {
    mkdirSync(dirname(join(root, rel)), { recursive: true });
    writeFileSync(join(root, rel), text);
  }
  return root;
}

export async function loadIndex(root) {
  return import(pathToFileURL(join(root, "src", "index.ts")).href);
}

/** The module's default plugin definition, {id, setup}; throws when it has another shape. */
export function pluginOf(mod) {
  const def = mod.default;
  if (!def || typeof def !== "object" || typeof def.id !== "string" || typeof def.setup !== "function") {
    throw new Error("the module's default export is not an OpenCode 2 definition {id, setup}");
  }
  return def;
}

/**
 * A recording stand-in for the OpenCode 2 plugin context. Each transform runs at once
 * against an editor over `rec`; each hook is kept under rec.hooks["<domain>.<name>"];
 * rec.emit(event) delivers an event to every live subscription whose `types` take it;
 * the session's prompts land in rec.prompts.
 * `agents`, `skills` and `commands` seed what already exists before the plugin loads.
 */
export function recordingCtx({ directory = "/", project = directory, agents = {}, skills = {}, commands = [] } = {}) {
  const subs = new Set();
  const rec = { agents: structuredClone(agents), skills: structuredClone(skills), commands: {},
                hooks: {}, prompts: [], sessions: {}, messages: {}, synthetics: [],
                emit: (e) => { for (const s of subs) s(e); } };
  for (const name of commands) rec.commands[name] = { name, description: "the user's own" };
  const reg = () => ({ dispose: async () => {} });
  const keyed = (store, make) => ({
    list: () => Object.values(store),
    get: (id) => store[id],
    update: (id, fn) => { if (!store[id]) store[id] = make(id); fn(store[id]); },
    remove: (id) => { delete store[id]; },
  });
  const hook = (domain) => async (name, fn) => {
    (rec.hooks[`${domain}.${name}`] ??= []).push(fn);
    return reg();
  };
  const ctx = {
    location: { directory, project: { id: "prj", directory: project, canonical: project } },
    skill: { list: async () => ({ data: Object.values(rec.skills) }), transform: async (cb) => {
      const ed = keyed(rec.skills, (id) => ({ id, name: id, path: "", content: "" }));
      cb({ ...ed, add: (s) => { rec.skills[s.id] = s; } });
      return reg();
    } },
    agent: { list: async () => ({ data: Object.values(rec.agents) }), transform: async (cb) => {
      cb({ ...keyed(rec.agents, (id) => ({ id, name: id, mode: "all", hidden: false, permissions: [] })),
           default: () => {} });
      return reg();
    } },
    command: {
      list: async () => ({ data: Object.values(rec.commands).map(({ name, description }) => ({ name, description })) }),
      transform: async (cb) => { cb({ add: (d) => { rec.commands[d.name] = d; } }); return reg(); },
    },
    permission: { hook: hook("permission") },
    tool: { hook: hook("tool") },
    event: { subscribe: ({ types, signal } = {}) => {
      const queue = [];
      let wake = () => {};
      const push = (e) => { if (!types || types.includes(e?.type)) { queue.push(e); wake(); } };
      subs.add(push);
      return (async function* () {
        try {
          while (!signal?.aborted) {
            if (queue.length) { yield queue.shift(); continue; }
            await new Promise((r) => { wake = r; signal?.addEventListener("abort", r, { once: true }); });
          }
        } finally {
          subs.delete(push);
        }
      })();
    } },
    // session.get, session.context and session.synthetic as OpenCode 2.6.4 hands them to a
    // plugin (probed live, 2026-12-19): get -> the session ({id, parentID?, location}),
    // context -> its messages, oldest first; synthetic admits a message the session answers.
    session: {
      prompt: async (p) => { rec.prompts.push(p); return {}; },
      hook: hook("session"),
      get: async ({ sessionID }) => rec.sessions[sessionID] ?? { id: sessionID, location: { directory } },
      context: async ({ sessionID }) => rec.messages[sessionID] ?? [],
      synthetic: async (p) => { rec.synthetics.push(p); return {}; },
    },
  };
  return { ctx, rec };
}

/** Runs every hook registered under `key` on `event`, in order; resolves to "ok" or "threw: …". */
export async function fire(rec, key, event) {
  for (const fn of rec.hooks[key] ?? []) {
    const r = await call(fn, event);
    if (r !== "ok") return r;
  }
  return "ok";
}

/** A git repo; `plan` puts a plan in flight. */
export function newRepo({ plan = false } = {}) {
  const dir = scratch("repo");
  execFileSync("git", ["init", "-q", "--template=", dir], { stdio: "ignore" });
  if (plan) {
    mkdirSync(join(dir, ".claude"), { recursive: true });
    writeFileSync(join(dir, "plan.md"), "# Plan\n");
    writeFileSync(join(dir, ".claude", "plan-progress.json"),
      JSON.stringify({ plan: join(dir, "plan.md"), phase: "task", stage: 1, task: "1.1" }) + "\n");
  }
  return dir;
}

/** Calls a hook; resolves to "ok" or "threw: <message>". */
export async function call(fn, ...args) {
  try {
    await fn(...args);
    return "ok";
  } catch (e) {
    return `threw: ${e && e.message}`;
  }
}

// Payloads in the shapes OpenCode 2.5.1 hands a plugin.
export const subagentCall = (agent = "code-reviewer", description = "Stage 1 Tier-2 review", id = "call_sub") => ({
  tool: "subagent", sessionID: "ses_parent", agent: "build", messageID: "msg_1", id, codemode: false,
  input: { agent, description, prompt: "review the stage" },
});
export const shellCall = (command = "echo hi", id = "call_sh") => ({
  tool: "shell", sessionID: "ses_parent", agent: "build", messageID: "msg_1", id, codemode: false,
  input: { command, description: "run it" },
});

/** Waits until `fn()` is truthy, polling; throws after `ms`. */
export async function until(fn, ms = 5000) {
  const t0 = Date.now();
  while (!fn()) {
    if (Date.now() - t0 > ms) throw new Error("timed out waiting");
    await new Promise((r) => setTimeout(r, 25));
  }
}
