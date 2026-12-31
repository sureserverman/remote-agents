/**
 * opencode-staged-planning — the package's one OpenCode 2 plugin entry.
 *
 * Load it by listing the package's folder in the config's `plugins` array. The default
 * export is a plain definition {id, setup}, with no import from @opencode/plugin, so the
 * package loads with no dependencies installed. setup() does two things.
 *
 * 1. REGISTERS the package's skills, agents and commands through the context's transforms:
 *      skills    each skills/<name>/SKILL.md is added by ctx.skill.transform, id and name
 *                <name>, its frontmatter description, its body as the content;
 *      agents    each agents/<name>.md is created by ctx.agent.transform: description,
 *                mode, hidden, color and steps from its frontmatter, its body as the
 *                system prompt, and its `permissions` (one line of JSON: a list of
 *                {action, resource, effect}) appended after the rules the agent starts
 *                with. A `model` or `effort` in the file is never set: an agent runs on
 *                the session's model;
 *      commands  each commands/<name>.md is added by ctx.command.transform. Run, it prompts
 *                the session with its body, `$ARGUMENTS` and `$1`..`$9` written in from the
 *                argument line.
 *    `<planning-plugin>` in a body is written as the package's own folder.
 *    A skill, agent or command that already exists is the user's: it is kept, and one
 *    stderr line names the file that was skipped. OpenCode applies the user's own config
 *    and files after every plugin transform, so most of those replace ours later; when a
 *    list changes the plugin compares it with what it registered and names each file of
 *    its own that was replaced, once. A file the reader refuses is named on
 *    stderr and not registered; the package's suite checks that every shipped file
 *    registers.
 *
 * 2. ALLOWS THE PACKAGE FOLDER AS AN EXTERNAL DIRECTORY. Skills and agents read files
 *    across it (hooks/, references/, lib/), and OpenCode asks before a tool reaches outside
 *    the workspace. A permission `evaluate` hook turns an `external_directory` decision
 *    whose every resource lies inside the package folder into `allow`; the `read` and
 *    `edit` rules still decide what may be done there. OpenCode does not call the hook
 *    for a configured deny (its permission hook rules), and the hook leaves a deny alone
 *    besides, so a user's deny still wins.
 *
 * setup() never throws: a failure in one step is reported on stderr and the others run.
 *
 * Frontmatter is read by a small YAML subset, enough for the files this package ships:
 * `key: value` lines, nested maps by indentation, quoted keys and values, `>`/`|` block
 * scalars, and a list or map written as one line of JSON. A block list, an anchor, an
 * alias, a tag or a tab indent is refused rather than guessed at.
 *
 * Erasable TypeScript only: Node strips the types, so no enum, namespace or parameter property.
 */
import { existsSync, readdirSync, readFileSync, realpathSync } from "node:fs";
import { isAbsolute, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { createPlanContinue, createRunDriver } from "./plan-continue.ts";
import { createRunCard } from "./run-card.ts";
import { createReadOnlyShell, GUARDED } from "./read-only-shell.ts";

type YamlMap = Record<string, unknown>;
type Rule = { action: string; resource: string; effect: string };

// The package's folder, with no trailing separator, symlinks resolved: OpenCode names an
// external directory by its canonical path.
function packageRoot(): string {
  const raw = fileURLToPath(new URL("../", import.meta.url)).replace(/\/+$/, "");
  try {
    return realpathSync(raw);
  } catch {
    return raw;
  }
}
const PACKAGE_ROOT = packageRoot();
const LABEL = "opencode-staged-planning";

// ---- the YAML subset ---------------------------------------------------------------

const KEY_RE = /^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#\-?:[\]{},&*!|>%@`][^:]*?)\s*:(?:\s+(.*))?$/;

function fail(n: number, why: string): never {
  throw new Error(`frontmatter line ${n}: ${why}`);
}

function unquote(s: string, n: number): string {
  if (s.startsWith('"')) {
    try {
      return JSON.parse(s);
    } catch {
      fail(n, `unsupported escape in ${s}`);
    }
  }
  if (s.startsWith("'")) return s.slice(1, -1).replace(/''/g, "'");
  return s;
}

function scalar(raw: string, n: number): unknown {
  const s = raw.trim();
  const dq = s.match(/^("(?:[^"\\]|\\.)*")\s*(?:#.*)?$/);
  if (dq) return unquote(dq[1], n);
  const sq = s.match(/^('(?:[^']|'')*')\s*(?:#.*)?$/);
  if (sq) return unquote(sq[1], n);
  if (/^["']/.test(s)) fail(n, "unterminated quoted value");
  const cut = s.search(/\s#/);
  const v = cut >= 0 ? s.slice(0, cut).trimEnd() : s;
  if (/^[[{]/.test(v)) {
    try {
      return JSON.parse(v);
    } catch {
      fail(n, `a list or map value must be one line of JSON: ${JSON.stringify(v)}`);
    }
  }
  if (/^[\]}&*!%@`|>]/.test(v) || /^-(\s|$)/.test(v)) {
    fail(n, `unsupported value ${JSON.stringify(v)} (a list, flow collection, anchor, alias or tag)`);
  }
  if (v === "true") return true;
  if (v === "false") return false;
  if (v === "null" || v === "~") return null;
  if (/^-?\d+(\.\d+)?$/.test(v)) return Number(v);
  return v;
}

function parseYaml(src: string, firstLine: number): YamlMap {
  const lines = src.split("\n");
  let i = 0;
  const indentOf = (l: string) => (l.match(/^ */) as RegExpMatchArray)[0].length;
  const blank = (l: string) => /^\s*(#.*)?$/.test(l);

  function blockScalar(style: string, chomp: string, parent: number): string {
    const body: string[] = [];
    let bi = -1;
    while (i < lines.length) {
      const l = lines[i];
      if (l.trim() === "") { body.push(""); i++; continue; }
      const ind = indentOf(l);
      if (ind <= parent) break;
      if (/^ *\t/.test(l)) fail(firstLine + i, "tab indentation");
      if (bi < 0) bi = ind;
      if (ind < bi) fail(firstLine + i, "block scalar line indented less than its first line");
      body.push(l.slice(bi));
      i++;
    }
    let trail = 0;
    while (body.length && body[body.length - 1] === "") { body.pop(); trail++; }
    let text = "";
    if (style === "|") {
      text = body.join("\n");
    } else {
      let blanks = 0;
      let first = true;
      for (const l of body) {
        if (l === "") { blanks++; continue; }
        text += first ? l : blanks ? "\n".repeat(blanks) + l : " " + l;
        first = false;
        blanks = 0;
      }
    }
    if (!body.length) return "";
    if (chomp === "-") return text;
    if (chomp === "+") return text + "\n".repeat(trail + 1);
    return text + "\n";
  }

  function block(indent: number): YamlMap {
    const out: YamlMap = {};
    while (i < lines.length) {
      const l = lines[i];
      if (blank(l)) { i++; continue; }
      if (/^ *\t/.test(l)) fail(firstLine + i, "tab indentation");
      const ind = indentOf(l);
      if (ind < indent) return out;
      if (ind > indent) fail(firstLine + i, "unexpected indentation");
      const m = l.slice(ind).match(KEY_RE);
      if (!m) fail(firstLine + i, `not a "key: value" line: ${l.trim()}`);
      const key = unquote(m[1], firstLine + i);
      if (Object.prototype.hasOwnProperty.call(out, key)) fail(firstLine + i, `duplicate key ${key}`);
      const rest = (m[2] ?? "").trim();
      const at = firstLine + i;
      i++;
      if (rest === "" || rest.startsWith("#")) {
        let j = i;
        while (j < lines.length && blank(lines[j])) j++;
        if (j < lines.length && indentOf(lines[j]) > indent) {
          i = j;
          out[key] = block(indentOf(lines[j]));
        } else {
          out[key] = null;
        }
      } else {
        const bs = rest.match(/^([|>])([-+]?)\s*(?:#.*)?$/);
        out[key] = bs ? blockScalar(bs[1], bs[2], indent) : scalar(rest, at);
        // A plain value continues on more-indented lines, folded with single spaces.
        if (!bs && typeof out[key] === "string" && !/^["'[{]/.test(rest)) {
          while (i < lines.length && !blank(lines[i]) && indentOf(lines[i]) > indent) {
            if (/^ *\t/.test(lines[i])) fail(firstLine + i, "tab indentation");
            out[key] = `${out[key]} ${lines[i].trim()}`;
            i++;
          }
        }
      }
    }
    return out;
  }

  return block(0);
}

/** {data, body} of a Markdown file with optional `---` frontmatter; throws on an unsupported shape. */
function readMarkdown(text: string): { data: YamlMap; body: string } {
  const t = text.replace(/^﻿/, "").replace(/\r\n/g, "\n");
  if (!/^---[ \t]*\n/.test(t)) return { data: {}, body: t.trim() };
  const m = t.match(/^---[ \t]*\n(?:([\s\S]*?)\n)?---[ \t]*(?:\n|$)/);
  if (!m) throw new Error("frontmatter has no closing ---");
  return { data: parseYaml(m[1] ?? "", 2), body: t.slice(m[0].length).trim() };
}

// ---- registration ------------------------------------------------------------------

function report(what: string, why: unknown): void {
  try {
    console.error(`${LABEL}: not registered: ${what}: ${why instanceof Error ? why.message : String(why)}`);
  } catch {
    // stderr gone: nothing else to tell
  }
}

function kept(what: string, name: string, told?: Set<string>): void {
  if (told) {
    if (told.has(what)) return;
    told.add(what);
  }
  try {
    console.error(`${LABEL}: skipped ${what}: ${name} already exists, and that one is kept`);
  } catch {
    // stderr gone
  }
}

function mdFiles(dir: string): Array<{ name: string; file: string }> {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true })
    .filter((d) => d.isFile() && d.name.endsWith(".md"))
    .map((d) => ({ name: d.name.slice(0, -3), file: join(dir, d.name) }))
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
}

function skillDirs(dir: string): Array<{ name: string; file: string }> {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true })
    .filter((d) => d.isDirectory() && existsSync(join(dir, d.name, "SKILL.md")))
    .map((d) => ({ name: d.name, file: join(dir, d.name, "SKILL.md") }))
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
}

const PLACEHOLDER = "<planning-plugin>";
const withRoot = (body: string, root: string) => body.split(PLACEHOLDER).join(root);
// A description as written; a bare number or boolean in the frontmatter is kept as its text.
const descOf = (v: unknown): string | undefined =>
  typeof v === "string" ? v : typeof v === "number" || typeof v === "boolean" ? String(v) : undefined;

type Read = { name: string; rel: string; data: YamlMap; body: string };

/** Each file read and checked; one the reader refuses is reported and left out. */
function readAll(list: Array<{ name: string; file: string }>, rel: (n: string) => string,
                 check: (r: Read) => void): Read[] {
  const out: Read[] = [];
  for (const { name, file } of list) {
    try {
      const { data, body } = readMarkdown(readFileSync(file, "utf8"));
      if (!body) throw new Error("empty body");
      const r = { name, rel: rel(name), data, body };
      check(r);
      out.push(r);
    } catch (e) {
      report(rel(name), e);
    }
  }
  return out;
}

const EFFECTS = new Set(["allow", "ask", "deny"]);

function rules(v: unknown): Rule[] {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v)) throw new Error("permissions is not a list");
  return v.map((r, i) => {
    const ok = r && typeof r === "object" && typeof r.action === "string" && typeof r.resource === "string"
      && EFFECTS.has(r.effect) && Object.keys(r).length === 3;
    if (!ok) throw new Error(`permissions[${i}] is not {action, resource, effect}`);
    return { action: r.action, resource: r.resource, effect: r.effect };
  });
}

const AGENT_KEYS = new Set(["description", "mode", "hidden", "color", "steps", "permissions"]);
// Never set: an agent runs on the session's model.
const AGENT_IGNORED = new Set(["model", "effort"]);

function checkAgent(r: Read): void {
  for (const k of Object.keys(r.data)) {
    if (!AGENT_KEYS.has(k) && !AGENT_IGNORED.has(k)) throw new Error(`unknown frontmatter key ${k}`);
  }
  rules(r.data.permissions);
}

function argv(text: string): string[] {
  return text.trim() ? text.trim().split(/\s+/) : [];
}

function fill(template: string, text: string): string {
  const args = argv(text);
  // One pass, so argument text that itself holds `$1` is never rewritten.
  return template.replace(/\$ARGUMENTS|\$([1-9])/g, (_m, d?: string) => (d ? args[Number(d) - 1] ?? "" : text));
}

function names(listed: unknown): Set<string> {
  const arr = Array.isArray(listed) ? listed : Array.isArray((listed as any)?.data) ? (listed as any).data : [];
  return new Set(arr.map((c: any) => c?.name).filter((n: unknown) => typeof n === "string"));
}

// What one setup() registered of each kind: name -> the value a replacing copy would not
// share (a skill's path, an agent's system prompt, a command's description), and the
// files already named on stderr. Per setup: OpenCode may load the plugin once per location.
type Ours = Map<string, { rel: string; mark: string; shell?: string[] }>;
// `held`: the read-only hook is in place, so a guarded agent may keep its shell.
type State = { ours: Record<"skill" | "agent" | "command", Ours>; told: Set<string>; held: boolean };
const newState = (): State =>
  ({ ours: { skill: new Map(), agent: new Map(), command: new Map() }, told: new Set(), held: false });

async function registerSkills(ctx: any, root: string, st: State): Promise<void> {
  const list = readAll(skillDirs(join(root, "skills")), (n) => `skills/${n}`, () => {});
  if (!list.length) return;
  await ctx.skill.transform((editor: any) => {
    for (const s of list) {
      if (editor.get(s.name)) { kept(`skills/${s.name}`, `a skill named ${s.name}`, st.told); continue; }
      st.ours.skill.set(s.name, { rel: `skills/${s.name}`, mark: join(root, "skills", s.name, "SKILL.md") });
      editor.add({
        id: s.name,
        name: s.name,
        ...(descOf(s.data.description) !== undefined ? { description: descOf(s.data.description) } : {}),
        path: join(root, "skills", s.name, "SKILL.md"),
        content: withRoot(s.body, root),
      });
    }
  });
}

async function registerAgents(ctx: any, root: string, st: State): Promise<void> {
  const list = readAll(mdFiles(join(root, "agents")), (n) => `agents/${n}.md`, checkAgent);
  if (!list.length) return;
  await ctx.agent.transform((editor: any) => {
    for (const a of list) {
      if (editor.get(a.name)) { kept(a.rel, `an agent named ${a.name}`, st.told); continue; }
      st.ours.agent.set(a.name, { rel: a.rel, mark: withRoot(a.body, root), shell: shellRules(rules(a.data.permissions)) });
      editor.update(a.name, (agent: any) => {
        for (const k of ["mode", "hidden", "color", "steps"]) {
          if (a.data[k] !== undefined && a.data[k] !== null) agent[k] = a.data[k];
        }
        if (descOf(a.data.description) !== undefined) agent.description = descOf(a.data.description);
        agent.system = withRoot(a.body, root);
        agent.permissions = [...(Array.isArray(agent.permissions) ? agent.permissions : []), ...rules(a.data.permissions),
                             // Its list alone would let a write through: no hook, no shell.
                             ...(GUARDED.has(a.name) && !st.held ? [{ action: "shell", resource: "*", effect: "deny" }] : [])];
        delete agent.model;
      });
    }
  });
}

const shellRules = (list: any): string[] =>
  (Array.isArray(list) ? list : []).filter((r: any) => r?.action === "shell")
    .map((r: any) => JSON.stringify([r.resource, r.effect]));

/** Whether every one of `ours` is in `listed`, in order. OpenCode lists the user's own rules,
 *  global ones too, with an agent's, so more rules than ours say nothing about whose it is. */
const holdsRules = (listed: string[], ours: string[]): boolean => {
  let at = 0;
  for (const r of listed) if (r === ours[at]) at++;
  return at === ours.length;
};

/**
 * False only when the listed agent of that name is known to be the user's: neither its prompt
 * nor its shell rules are ours. While our rules are in it, whatever was added, it needs the hook.
 */
async function agentIsOurs(ctx: any, st: State, name: string): Promise<boolean> {
  const ours = st.ours.agent.get(name);
  if (!ours) return false;
  try {
    const listed = await ctx.agent.list();
    const arr: any[] = Array.isArray(listed) ? listed : Array.isArray(listed?.data) ? listed.data : [];
    const found = arr.find((a) => (a?.id ?? a?.name) === name);
    return !found || typeof found.system !== "string" || found.system === ours.mark
      || (ours.shell !== undefined && holdsRules(shellRules(found.permissions), ours.shell));
  } catch {
    return true;
  }
}

async function holdReadOnly(ctx: any, _root: string, st: State): Promise<void> {
  await createReadOnlyShell((name) => agentIsOurs(ctx, st, name))(ctx);
  st.held = true;
}

async function registerCommands(ctx: any, root: string, st: State): Promise<void> {
  const list = readAll(mdFiles(join(root, "commands")), (n) => `commands/${n}.md`, () => {});
  if (!list.length) return;
  let existing = new Set<string>();
  try {
    existing = names(await ctx.command.list());
  } catch {
    // unknown: register every command
  }
  const fresh = list.filter((c) => {
    if (!existing.has(c.name)) return true;
    kept(c.rel, `a command named ${c.name}`, st.told);
    return false;
  });
  if (!fresh.length) return;
  await ctx.command.transform((editor: any) => {
    for (const c of fresh) {
      const template = withRoot(c.body, root);
      st.ours.command.set(c.name, { rel: c.rel, mark: descOf(c.data.description) ?? "" });
      editor.add({
        name: c.name,
        ...(descOf(c.data.description) !== undefined ? { description: descOf(c.data.description) } : {}),
        execute: async ({ sessionID, prompt, delivery }: any) => {
          await ctx.session.prompt({ ...prompt, sessionID, delivery, text: fill(template, String(prompt?.text ?? "")) });
        },
      });
    }
  });
}

// OpenCode applies the user's own agents, skills and commands (config and files) on every
// rebuild, after every plugin transform, so the editor above never sees them and theirs
// replaces ours. When a list changes, each of ours whose listed copy is no longer the one
// registered is named on stderr, once. A command is told apart by its description only (the
// list carries no more): a user command with the very same description, or one replacing a
// command of ours that has none, is not named.
const MARK: Record<string, (x: any) => string> = {
  skill: (x) => String(x?.path ?? ""),
  agent: (x) => String(x?.system ?? ""),
  command: (x) => String(x?.description ?? ""),
};
const KIND_WORD: Record<string, string> = { skill: "a skill", agent: "an agent", command: "a command" };

function watchReplaced(ctx: any, st: State): () => void {
  const check = async (kind: "skill" | "agent" | "command"): Promise<void> => {
    try {
      if (!st.ours[kind].size) return;
      const listed = await ctx[kind].list();
      const arr: any[] = Array.isArray(listed) ? listed : Array.isArray(listed?.data) ? listed.data : [];
      for (const item of arr) {
        const name = item?.id ?? item?.name;
        const ours = st.ours[kind].get(name);
        if (!ours || (kind === "command" && !ours.mark) || MARK[kind](item) === ours.mark) continue;
        kept(ours.rel, `${KIND_WORD[kind]} named ${name}`, st.told);
      }
    } catch {
      // a list that cannot be read reports nothing
    }
  };
  const controller = new AbortController();
  try {
    const stream = ctx.event.subscribe({ types: ["agent.updated", "skill.updated", "command.updated"],
                                         signal: controller.signal });
    void (async () => {
      try {
        for await (const ev of stream) await check(String(ev?.type ?? "").split(".")[0] as any);
      } catch {
        // the stream ended
      }
    })();
  } catch {
    // no event stream: the delayed check below still runs
  }
  const timer = setTimeout(() => {
    void check("agent").then(() => check("skill")).then(() => check("command"));
  }, 3000);
  (timer as any).unref?.();
  return () => {
    controller.abort();
    clearTimeout(timer);
  };
}

const inside = (resource: unknown, root: string): boolean => {
  if (typeof resource !== "string" || !isAbsolute(resource)) return false;
  const dir = normalize(resource.replace(/\/\*+$/, ""));
  return dir === root || dir.startsWith(`${root}/`);
};

async function allowPackageReads(ctx: any, root: string): Promise<void> {
  await ctx.permission.hook("evaluate", (event: any) => {
    try {
      if (event?.action !== "external_directory" || event.effect === "deny") return;
      const res = event.resources;
      if (Array.isArray(res) && res.length && res.every((r: unknown) => inside(r, root))) event.effect = "allow";
    } catch {
      // decides nothing
    }
  });
}

// ---- the plugin --------------------------------------------------------------------

export default {
  id: "staged-planning",
  async setup(ctx: any): Promise<() => void> {
    const cleanups: Array<() => void> = [];
    const st = newState();
    for (const [what, step] of [
      ["skills", registerSkills],
      ["read-only shell", holdReadOnly],       // before the agents, which need it
      ["agents", registerAgents],
      ["commands", registerCommands],
      ["permission", allowPackageReads],
      ["run-driver", (c: any) => createRunDriver()(c)],
      ["plan-continue", (c: any) => createPlanContinue()(c)],
      ["run-card", (c: any) => createRunCard()(c)],
      ["replaced copies", async (c: any, _r: string, s: State) => watchReplaced(c, s)],
    ] as Array<[string, (ctx: any, root: string, st: State) => Promise<unknown>]>) {
      try {
        const done = await step(ctx, PACKAGE_ROOT, st);
        if (typeof done === "function") cleanups.push(done as () => void);
      } catch (e) {
        report(what, e);
      }
    }
    return () => {
      for (const c of cleanups) {
        try {
          c();
        } catch {
          // unloading: nothing to report to
        }
      }
    };
  },
};
