/**
 * Pi dispatch helpers: role catalog, clean briefs, read-only reviewer input,
 * bounded child pool, JSON event parsing, usage accounting and cancellation.
 *
 * This module imports no Pi package: the extension entry (index.ts) is the only
 * place Pi extension imports live, and every rule here is deterministic and
 * testable with Node.
 *
 * A child is the installed Pi binary spawned by argv with:
 *   --mode json --print --no-session --no-extensions --no-context-files
 *   --no-skills --no-prompt-templates --no-mcp --no-approve --tools <role tools>
 *   --provider <parent's> --model <parent's>
 * Its prompt is written to stdin; stdout is strict JSONL events and stderr is
 * captured for diagnostics. Children never commit, touch files outside their
 * scope, or load project prompt files, skills, extensions or MCP servers.
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const PI_TOOLS = new Set(["read", "bash", "edit", "write", "grep", "find", "ls"]);
export const READ_ONLY_TOOLS = ["read", "grep", "find", "ls"];
export const WRITE_TOOLS = new Set(["bash", "edit", "write"]);
export const REQUIRED_ROLES = [
  "architecture-researcher",
  "code-reviewer",
  "design-handoff-reproducer",
  "goal-evaluator",
  "general-worker",
];
export const DEFAULT_CONCURRENCY = 2;
export const MAX_CONCURRENCY = 8;
/** A bound on a hung child, not a work budget: one task's Test alone may take 300 seconds. */
export const DEFAULT_TIMEOUT_MS = 1_800_000;
export const MAX_BRIEF = 80_000;
export const MAX_EVENT_BYTES = 2_000_000;
export const MAX_STDERR_BYTES = 16_000;
const KILL_GRACE_MS = 300;
const SCOPE_SEPARATOR = "/";

export class DispatchError extends Error {}

export type Role = {
  name: string;
  description: string;
  tools: string[];
  body: string;
  path: string;
  pins: string[];
};

export type DispatchRequest = {
  role: string;
  task: string;
  scopes?: string[];
  files?: string[];
  diff?: string;
  stage_goal?: string;
  decisions?: string;
  stack_skill?: string;
  timeout_ms?: number;
};

export type Brief = {
  role: string;
  tools: string[];
  task: string;
  diff: string;
  scopes: string[];
  files: string[];
  stage_goal: string;
  decisions: string;
  stack_skill: string;
  instructions: string;
  plugin_root: string;
};

export type Usage = {
  turns: number;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  cost: number;
  contextTokens: number;
};

export type Summary = {
  output: string;
  usage: Usage;
  model: string | null;
  stopReason: string | null;
  errorMessage: string | null;
  aborted: boolean;
  assistantMessages: number;
};

export type ChildResult = {
  id: string;
  role: string | null;
  status: "completed" | "failed" | "aborted" | "timeout";
  exitCode: number | null;
  signal: string | null;
  output: string;
  usage: Usage;
  model: string | null;
  stopReason: string | null;
  error: string | null;
  stderr: string;
  events: number;
  malformedEvents: number;
  partial: string;
  durationMs: number;
};

export type WorkerSpec = {
  id?: string;
  role?: string;
  command?: string;
  args?: string[];
  argv?: string[];
  prompt?: string;
  cwd?: string;
  env?: Record<string, string | undefined>;
  timeoutMs?: number;
};

/** The parent session's model, as Pi's `ctx.model` names it. */
export type ParentModel = { provider: string; id: string };

export type DispatchOptions = {
  model?: ParentModel;
  /** The SKILL.md of a skill installed in the parent session, by name. */
  skillPath?: (name: string) => string | undefined;
  root?: string;
  cwd?: string;
  concurrency?: number;
  timeoutMs?: number;
  signal?: AbortSignal;
  handoffMarker?: string;
};

export type PoolReport = {
  children: Array<Record<string, unknown>>;
  overlaps: string[][];
  allExited: boolean;
  results: ChildResult[];
};

type WorkerEntry = {
  index: number;
  id: string;
  role: string | null;
  spec: WorkerSpec;
  status: "queued" | "running" | "completed" | "failed" | "aborted" | "timeout";
  child: any;
  pid: number | null;
  startedAt: number | null;
  endedAt: number | null;
  cancelled: boolean;
  timedOut: boolean;
  exitCode: number | null;
  signal: string | null;
  reader: JsonEventReader;
  events: any[];
  stderr: string;
  spawnError: string | null;
  timer: any;
  killTimer: any;
  result: ChildResult | null;
  resolve: (result: ChildResult) => void;
  promise: Promise<ChildResult>;
};

export function defaultRoot(): string {
  return dirname(dirname(fileURLToPath(import.meta.url)));
}

function frontmatterParts(text: string): { fm: string; body: string } | null {
  if (!text.startsWith("---\n") && !text.startsWith("---\r\n")) return null;
  const start = text.indexOf("\n") + 1;
  const end = text.indexOf("\n---", start - 1);
  if (end < 0) return null;
  const after = text.indexOf("\n", end + 4);
  return {
    fm: text.slice(start, end),
    body: (after < 0 ? "" : text.slice(after + 1)).replace(/^\s*\n/, ""),
  };
}

function parseTools(lines: string[]): string[] {
  const tools: string[] = [];
  let inTools = false;
  for (const line of lines) {
    if (!inTools) {
      const m = line.match(/^tools:[ \t]*(.*)$/);
      if (!m) continue;
      const rest = m[1].trim();
      inTools = true;
      if (rest.startsWith("[") && rest.endsWith("]")) {
        for (const part of rest.slice(1, -1).split(",")) {
          const value = part.trim().replace(/^['"]|['"]$/g, "");
          if (value) tools.push(value);
        }
        inTools = false;
      } else if (rest) {
        tools.push(rest.replace(/^['"]|['"]$/g, ""));
        inTools = false;
      }
      continue;
    }
    const item = line.match(/^\s+-\s*(.*)$/);
    if (item) {
      const value = item[1].trim().replace(/^['"]|['"]$/g, "");
      if (value) tools.push(value);
      continue;
    }
    if (line.trim() === "" || /^\s/.test(line)) continue;
    inTools = false;
  }
  return tools;
}

export function loadRoles(root: string = defaultRoot()): Record<string, Role> {
  const dir = join(root, "agents");
  const out: Record<string, Role> = {};
  if (!existsSync(dir)) return out;
  for (const name of readdirSync(dir).sort()) {
    if (!name.endsWith(".md") || name === "README.md") continue;
    const path = join(dir, name);
    let text: string;
    try {
      text = readFileSync(path, "utf8");
    } catch {
      continue;
    }
    const parts = frontmatterParts(text);
    if (!parts) continue;
    const lines = parts.fm.split(/\r?\n/);
    let roleName = name.slice(0, -3);
    let description = "";
    const pins: string[] = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const nameMatch = line.match(/^name:[ \t]*(.*)$/);
      if (nameMatch) {
        const value = nameMatch[1].trim().replace(/^['"]|['"]$/g, "");
        if (value) roleName = value;
      }
      const descMatch = line.match(/^description:[ \t]*(.*)$/);
      if (descMatch) {
        const rest = descMatch[1].trim();
        if (rest === ">" || rest === "|") {
          const block: string[] = [];
          while (i + 1 < lines.length && /^\s+/.test(lines[i + 1])) {
            block.push(lines[++i].trim());
          }
          description = block.join(" ");
        } else {
          description = rest.replace(/^['"]|['"]$/g, "");
        }
      }
      if (/^(model|effort):/.test(line)) pins.push(line.trim());
    }
    const tools = parseTools(lines);
    out[roleName] = { name: roleName, description, tools, body: parts.body.trim(), path, pins };
  }
  return out;
}

export function roleCatalogProblems(root: string = defaultRoot()): string[] {
  const roles = loadRoles(root);
  const problems: string[] = [];
  for (const name of REQUIRED_ROLES) {
    const role = roles[name];
    if (!role) {
      problems.push(`missing role ${name}`);
      continue;
    }
    if (!role.tools.length) {
      problems.push(`${name}: tools is not a non-empty list`);
      continue;
    }
    const unknown = role.tools.filter((tool) => !PI_TOOLS.has(tool));
    if (unknown.length) problems.push(`${name}: unknown Pi tools ${JSON.stringify(unknown)}`);
    if (new Set(role.tools).size !== role.tools.length) {
      problems.push(`${name}: duplicate tool entries`);
    }
    if (role.pins.length) {
      problems.push(`${name}: carries an inherited pin ${JSON.stringify(role.pins)}`);
    }
  }
  const reviewer = roles["code-reviewer"];
  if (reviewer) {
    const tools = [...reviewer.tools].sort();
    const want = [...READ_ONLY_TOOLS].sort();
    if (JSON.stringify(tools) !== JSON.stringify(want)) {
      problems.push(
        `code-reviewer: tools are ${JSON.stringify(reviewer.tools)}, want ` +
          `${JSON.stringify(READ_ONLY_TOOLS)} (read-only, no shell or write tool)`,
      );
    }
  }
  return problems;
}

export function requireRoleCatalog(root: string = defaultRoot()): Record<string, Role> {
  const problems = roleCatalogProblems(root);
  if (problems.length) {
    throw new DispatchError(`role catalog invalid: ${problems.join("; ")}`);
  }
  return loadRoles(root);
}

export function roleTools(role: string, root: string = defaultRoot()): string[] {
  const roles = loadRoles(root);
  if (!roles[role]) {
    throw new DispatchError(`unknown role ${JSON.stringify(role)}; installed: ${Object.keys(roles).sort().join(", ")}`);
  }
  return [...roles[role].tools];
}

export function requireReviewIsolated(root: string = defaultRoot()): Role {
  const roles = loadRoles(root);
  const reviewer = roles["code-reviewer"];
  if (!reviewer) {
    throw new DispatchError("required review blocked: reviewer role is missing");
  }
  const tools = [...reviewer.tools].sort();
  const want = [...READ_ONLY_TOOLS].sort();
  if (JSON.stringify(tools) !== JSON.stringify(want)) {
    throw new DispatchError(
      "required review blocked: code-reviewer is not isolated " +
        `(tools=${JSON.stringify(reviewer.tools)}, want read/grep/find/ls only)`,
    );
  }
  if (reviewer.pins.length) {
    throw new DispatchError("required review blocked: code-reviewer carries an inherited pin");
  }
  return reviewer;
}

export function checkDispatch(
  role: string,
  requestedTools: string[],
  root: string = defaultRoot(),
): { allowed: boolean; denied: string[]; role: string; tools: string[] } {
  const allowedTools = roleTools(role, root);
  const allowedSet = new Set(allowedTools);
  const denied = [...new Set(requestedTools)].filter((tool) => !allowedSet.has(tool)).sort();
  return { allowed: denied.length === 0, denied, role, tools: allowedTools };
}

/** A reviewer must see the whole diff or not be started: a cut one can hide the defect. */
function requireWholeDiff(size: number, limit: number, unit: string): void {
  if (size <= limit) return;
  throw new DispatchError(
    `the diff is ${size} ${unit}, over the ${limit} limit, and is never cut: split it by path ` +
      "and send one review request per part",
  );
}

const SHORTEN = "shorten it, or name a file for the worker to read";

/** A cut task or decision is one the worker cannot follow, and nobody would see it. */
function whole(field: string, value: unknown, limit: number): string {
  const text = String(value ?? "");
  if (text.length <= limit) return text;
  throw new DispatchError(
    `the ${field} is ${text.length} characters, over the ${limit} limit, and is never cut: ${SHORTEN}`,
  );
}

export function makeBrief(
  role: string,
  task: string,
  options: {
    diff?: string;
    scopes?: string[];
    files?: string[];
    stage_goal?: string;
    decisions?: string;
    stack_skill?: string;
    parent?: unknown;
    root?: string;
  } = {},
): Brief {
  const root = options.root ?? defaultRoot();
  const roles = loadRoles(root);
  const selected = roles[role];
  if (!selected) {
    throw new DispatchError(`unknown role ${JSON.stringify(role)}`);
  }
  if (options.parent !== undefined && options.parent !== null && typeof options.parent !== "object") {
    throw new DispatchError("parent context must be a JSON object when given");
  }
  const instructions = selected.body.replaceAll("<planning-plugin>", root);
  const diff = String(options.diff ?? "");
  requireWholeDiff(diff.length, MAX_BRIEF, "characters");
  return {
    role: selected.name,
    tools: [...selected.tools],
    task: whole("task", task, 20000),
    diff,
    scopes: (options.scopes ?? []).map((scope) => String(scope)),
    files: (options.files ?? []).map((file) => String(file)),
    stage_goal: whole("stage goal", options.stage_goal, 4000),
    decisions: whole("decisions", options.decisions, 4000),
    stack_skill: String(options.stack_skill ?? ""),
    instructions,
    plugin_root: root,
  };
}

export function renderPrompt(brief: Brief): string {
  const sections: string[] = [
    `# Role: ${brief.role}`,
    "",
    brief.instructions,
    "",
    "## Task",
    brief.task || "(no task supplied)",
  ];
  if (brief.files.length) sections.push("", "## Files", ...brief.files.map((file) => `- ${file}`));
  if (brief.scopes.length) sections.push("", "## Scopes", ...brief.scopes.map((scope) => `- ${scope}`));
  if (brief.stage_goal) sections.push("", "## Stage goal", brief.stage_goal);
  if (brief.decisions) sections.push("", "## Decisions in force", brief.decisions);
  if (brief.stack_skill) sections.push("", `## Stack skill — read ${brief.stack_skill} first`);
  if (brief.diff) sections.push("", "## Read-only diff", brief.diff);
  return sections.join("\n") + "\n";
}

export function readOnlyDiff(
  repo: string,
  base: string,
  head: string,
  maxBytes = 60000,
): string {
  for (const ref of [base, head]) {
    if (!ref || ref.startsWith("-") || ref.includes("\0")) {
      throw new DispatchError(`bad revision ${JSON.stringify(ref)}`);
    }
  }
  const result = spawnSync(
    "git",
    ["-C", String(repo), "diff", "--no-ext-diff", "--no-color", "--unified=3", base, head, "--"],
    { encoding: "utf8", timeout: 60000, windowsHide: true, maxBuffer: maxBytes * 4 + 65536 },
  );
  if (result.error) {
    throw new DispatchError(`git diff failed: ${result.error.message}`);
  }
  if (result.status !== 0) {
    throw new DispatchError(
      `git diff ${base} ${head} exited ${result.status}: ${String(result.stderr || "").trim().slice(0, 200)}`,
    );
  }
  const data = String(result.stdout || "");
  requireWholeDiff(Buffer.byteLength(data, "utf8"), maxBytes, "bytes");
  return data;
}

function normalizeScope(scope: string): string {
  let value = String(scope).replace(/\\/g, "/");
  value = value.replace(/^(?:\.\/)+/, "");
  value = value.replace(/\/{2,}/g, "/");
  value = value.replace(/\/+$/, "");
  if (!value || value === "." || value === "/") return ".";
  return value;
}

export function scopesDisjoint(scopes: string[]): Array<[string, string]> {
  const norm = scopes.map(normalizeScope);
  const conflicts: Array<[string, string]> = [];
  for (let i = 0; i < norm.length; i++) {
    for (let j = i + 1; j < norm.length; j++) {
      const a = norm[i];
      const b = norm[j];
      if (a === "." || b === "." || a === b
          || a.startsWith(b + SCOPE_SEPARATOR) || b.startsWith(a + SCOPE_SEPARATOR)) {
        conflicts.push([a, b]);
      }
    }
  }
  return conflicts;
}

export function buildPiArgs(role: string, tools: string[], model?: ParentModel): string[] {
  if (!Array.isArray(tools) || tools.length === 0) {
    throw new DispatchError(`role ${JSON.stringify(role)} has no tools`);
  }
  const cleaned: string[] = [];
  for (const raw of tools) {
    const tool = String(raw);
    if (!PI_TOOLS.has(tool)) {
      throw new DispatchError(`unknown Pi tool ${JSON.stringify(tool)} for role ${JSON.stringify(role)}`);
    }
    if (!cleaned.includes(tool)) cleaned.push(tool);
  }
  if (role === "code-reviewer") {
    const want = [...READ_ONLY_TOOLS].sort();
    const got = [...cleaned].sort();
    if (JSON.stringify(got) !== JSON.stringify(want)) {
      throw new DispatchError("code-reviewer child needs read/grep/find/ls only");
    }
  }
  return [
    "--mode",
    "json",
    "--print",
    "--no-session",
    "--no-extensions",
    "--no-context-files",
    "--no-skills",
    "--no-prompt-templates",
    "--no-mcp",
    "--no-approve",
    "--tools",
    cleaned.join(","),
    ...(model ? ["--provider", model.provider, "--model", model.id] : []),
  ];
}

export function resolvePiCommand(
  env: Record<string, string | undefined> = process.env,
  argv: string[] = process.argv,
): { command: string; args: string[] } {
  const override = env.PI_DISPATCH_PI_BIN;
  if (typeof override === "string" && override.trim()) {
    return { command: override, args: [] };
  }
  const script = argv[1];
  const virtual = typeof script === "string" &&
    (script.startsWith("/$bunfs/root/") || /^[A-Za-z]:[\\/]~BUN[\\/]root[\\/]/.test(script));
  if (typeof script === "string" && script && !virtual && existsSync(script)) {
    return { command: process.execPath, args: [script] };
  }
  const execName = basename(process.execPath).toLowerCase();
  if (!/^(node|bun)(\.exe)?$/.test(execName)) {
    return { command: process.execPath, args: [] };
  }
  return { command: "pi", args: [] };
}

function newUsage(): Usage {
  return { turns: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0, contextTokens: 0 };
}

function finiteNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function messageText(message: any): string {
  const content = message?.content;
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((part: any) => (part && typeof part.text === "string" ? part.text : ""))
    .filter(Boolean)
    .join("\n");
}

/** Parse strict JSONL; a record without a terminating LF is only ever partial. */
export class JsonEventReader {
  buffer = "";
  events: any[] = [];
  malformed = 0;

  push(chunk: string): any[] {
    this.buffer += String(chunk ?? "");
    const added: any[] = [];
    for (;;) {
      const at = this.buffer.indexOf("\n");
      if (at < 0) break;
      let line = this.buffer.slice(0, at);
      this.buffer = this.buffer.slice(at + 1);
      if (line.endsWith("\r")) line = line.slice(0, -1);
      if (!line.trim()) continue;
      try {
        const value = JSON.parse(line);
        if (value && typeof value === "object" && !Array.isArray(value)) {
          this.events.push(value);
          added.push(value);
        } else {
          this.malformed++;
        }
      } catch {
        this.malformed++;
      }
    }
    return added;
  }

  finish(): { partial: string } {
    return { partial: this.buffer };
  }
}

export function parseJsonEvents(text: string): { events: any[]; malformed: number; partial: string } {
  const reader = new JsonEventReader();
  reader.push(text);
  const { partial } = reader.finish();
  return { events: reader.events, malformed: reader.malformed, partial };
}

export function summarizeEvents(events: any[]): Summary {
  const usage = newUsage();
  let output = "";
  let model: string | null = null;
  let stopReason: string | null = null;
  let errorMessage: string | null = null;
  let aborted = false;
  let assistantMessages = 0;

  for (const event of events) {
    if (!event || typeof event !== "object") continue;
    if (event.type === "message_end" && event.message && event.message.role === "assistant") {
      const message = event.message;
      assistantMessages++;
      usage.turns += 1;
      usage.input += finiteNumber(message.usage?.input);
      usage.output += finiteNumber(message.usage?.output);
      usage.cacheRead += finiteNumber(message.usage?.cacheRead);
      usage.cacheWrite += finiteNumber(message.usage?.cacheWrite);
      usage.cost += finiteNumber(message.usage?.cost?.total);
      if (Number.isFinite(message.usage?.totalTokens)) {
        usage.contextTokens = finiteNumber(message.usage?.totalTokens);
      } else if (Number.isFinite(message.usage?.input)) {
        usage.contextTokens =
          finiteNumber(message.usage?.input) +
          finiteNumber(message.usage?.output) +
          finiteNumber(message.usage?.cacheRead) +
          finiteNumber(message.usage?.cacheWrite);
      }
      if (typeof message.model === "string" && message.model) model = message.model;
      if (typeof message.stopReason === "string") stopReason = message.stopReason;
      if (typeof message.errorMessage === "string" && message.errorMessage) {
        errorMessage = message.errorMessage;
      }
      const text = messageText(message);
      if (text) output = text;
    } else if (event.type === "agent_settled" && event.aborted === true) {
      aborted = true;
    } else if (event.type === "extension_error" && typeof event.error === "string") {
      errorMessage = event.error;
    }
  }
  return { output, usage, model, stopReason, errorMessage, aborted, assistantMessages };
}

function workerEntry(index: number, spec: WorkerSpec): WorkerEntry {
  let resolve!: (result: ChildResult) => void;
  const promise = new Promise<ChildResult>((done) => {
    resolve = done;
  });
  return {
    index,
    id: String(spec.id ?? `worker-${index + 1}`),
    role: spec.role ?? null,
    spec,
    status: "queued",
    child: null,
    pid: null,
    startedAt: null,
    endedAt: null,
    cancelled: false,
    timedOut: false,
    exitCode: null,
    signal: null,
    reader: new JsonEventReader(),
    events: [],
    stderr: "",
    spawnError: null,
    timer: null,
    killTimer: null,
    result: null,
    resolve,
    promise,
  };
}

export class WorkerPool {
  concurrency: number;
  timeoutMs: number;
  entries: WorkerEntry[] = [];
  started = false;
  cancelling = false;
  cancelDone: Promise<PoolReport> | null = null;

  constructor(options: { concurrency?: number; timeoutMs?: number } = {}) {
    const requested = Number.isFinite(options.concurrency) ? Number(options.concurrency) : DEFAULT_CONCURRENCY;
    this.concurrency = Math.max(1, Math.min(MAX_CONCURRENCY, Math.floor(requested)));
    const timeout = Number.isFinite(options.timeoutMs) ? Number(options.timeoutMs) : DEFAULT_TIMEOUT_MS;
    this.timeoutMs = Math.max(1, Math.floor(timeout));
  }

  start(workers: WorkerSpec[]): void {
    if (this.started) throw new DispatchError("pool already started");
    this.started = true;
    this.entries = workers.map((spec, index) => workerEntry(index, spec));
    this._pump();
  }

  _pump(): void {
    if (this.cancelling) return;
    for (const entry of this.entries) {
      if (entry.status === "queued" && this._running() < this.concurrency) this._launch(entry);
    }
    if (this.cancelling) {
      for (const entry of this.entries) {
        if (entry.status === "queued") this._finalize(entry, null, null);
      }
    }
  }

  _running(): number {
    return this.entries.filter((entry) => entry.status === "running").length;
  }

  _launch(entry: WorkerEntry): void {
    const spec = entry.spec;
    let command = spec.command;
    let args = spec.args ?? [];
    if (spec.argv && spec.argv.length) {
      command = spec.argv[0];
      args = spec.argv.slice(1);
    }
    if (!command) {
      entry.spawnError = "no command supplied";
      entry.status = "failed";
      this._finalize(entry, null, null);
      return;
    }
    entry.status = "running";
    entry.startedAt = Date.now();
    const env: Record<string, string | undefined> = { ...process.env, ...(spec.env ?? {}) };
    let child: any;
    try {
      child = spawn(command, args, {
        cwd: spec.cwd,
        env,
        stdio: ["pipe", "pipe", "pipe"],
        detached: process.platform !== "win32",
        shell: false,
        windowsHide: true,
      });
    } catch (error: any) {
      entry.spawnError = `Failed to spawn ${command}: ${error?.message ?? error}`;
      entry.status = "failed";
      this._finalize(entry, null, null);
      return;
    }
    entry.child = child;
    entry.pid = typeof child.pid === "number" ? child.pid : null;
    try {
      child.stdout?.setEncoding("utf8");
      child.stderr?.setEncoding("utf8");
    } catch {
      /* ignore */
    }
    child.stdout?.on("data", (chunk: string) => {
      const added = entry.reader.push(chunk);
      for (const event of added) entry.events.push(event);
    });
    child.stderr?.on("data", (chunk: string) => {
      entry.stderr = (entry.stderr + String(chunk)).slice(-MAX_STDERR_BYTES);
    });
    child.on("error", (error: any) => {
      entry.spawnError = `Failed to spawn ${command}: ${error?.message ?? error}`;
      if (entry.status === "running" && entry.pid === null) {
        entry.status = "failed";
        this._finalize(entry, null, null);
      }
    });
    child.on("close", (code: number | null, signal: string | null) => {
      this._finalize(entry, code, signal);
    });
    const timeout = Number.isFinite(spec.timeoutMs) && Number(spec.timeoutMs) > 0
      ? Number(spec.timeoutMs)
      : this.timeoutMs;
    entry.timer = setTimeout(() => {
      if (entry.status !== "running" || entry.result) return;
      entry.timedOut = true;
      this._killGroup(entry, "SIGTERM");
      entry.killTimer = setTimeout(() => this._killGroup(entry, "SIGKILL"), KILL_GRACE_MS);
    }, timeout);
    try {
      if (child.stdin) {
        child.stdin.on("error", () => {
          /* child may exit before reading all input */
        });
        child.stdin.end(spec.prompt ?? "");
      }
    } catch {
      /* close handler still settles */
    }
  }

  _killGroup(entry: WorkerEntry, sig: string): void {
    const pid = entry.pid;
    if (!pid) {
      try {
        entry.child?.kill(sig);
      } catch {
        /* already gone */
      }
      return;
    }
    try {
      if (process.platform !== "win32") process.kill(-pid, sig);
      else entry.child?.kill(sig);
    } catch {
      try {
        entry.child?.kill(sig);
      } catch {
        /* already gone */
      }
    }
  }

  _finalize(entry: WorkerEntry, exitCode: number | null, signal: string | null): void {
    if (entry.result) return;
    if (entry.timer) clearTimeout(entry.timer);
    if (entry.killTimer) clearTimeout(entry.killTimer);
    if (entry.cancelled) entry.status = "aborted";
    else if (entry.timedOut) entry.status = "timeout";
    const finished = entry.reader.finish();
    const summary = summarizeEvents(entry.events);
    const partial = finished.partial;
    let status: ChildResult["status"] = "completed";
    let error: string | null = null;
    if (entry.cancelled) {
      status = "aborted";
      error = "cancelled";
    } else if (entry.timedOut) {
      status = "timeout";
      error = `timed out after ${entry.spec.timeoutMs ?? this.timeoutMs} ms`;
    } else if (entry.spawnError) {
      status = "failed";
      error = entry.spawnError;
    } else if (signal) {
      status = "failed";
      error = `child terminated by signal ${signal}`;
    } else if (exitCode !== 0) {
      status = "failed";
      error = `child exited with code ${exitCode}`;
    } else if (entry.reader.malformed > 0) {
      status = "failed";
      error = `malformed JSON event (${entry.reader.malformed})`;
    } else if (partial.trim()) {
      status = "failed";
      error = "partial JSON event at end of output";
    } else if (summary.aborted) {
      status = "aborted";
      error = "child reported aborted";
    } else if (summary.stopReason === "error" || summary.errorMessage) {
      status = "failed";
      error = summary.errorMessage || "child reported an error";
    } else if (entry.events.length === 0) {
      status = "failed";
      error = "child emitted no JSON events";
    }
    entry.status = status;
    entry.exitCode = exitCode;
    entry.signal = signal;
    entry.endedAt = Date.now();
    const result: ChildResult = {
      id: entry.id,
      role: entry.role,
      status,
      exitCode,
      signal,
      output: summary.output,
      usage: summary.usage,
      model: summary.model,
      stopReason: summary.stopReason,
      error,
      stderr: entry.stderr,
      events: entry.events.length,
      malformedEvents: entry.reader.malformed,
      partial,
      durationMs: entry.startedAt === null ? 0 : Math.max(0, entry.endedAt - entry.startedAt),
    };
    entry.result = result;
    entry.resolve(result);
    queueMicrotask(() => this._pump());
  }

  cancel(): Promise<PoolReport> {
    if (this.cancelDone) return this.cancelDone;
    this.cancelling = true;
    if (!this.started) {
      this.cancelDone = Promise.resolve(this.report());
      return this.cancelDone;
    }
    for (const entry of this.entries) {
      if (entry.status === "queued") {
        entry.cancelled = true;
        this._finalize(entry, null, null);
      } else if (entry.status === "running") {
        entry.cancelled = true;
        this._killGroup(entry, "SIGTERM");
        if (entry.killTimer) clearTimeout(entry.killTimer);
        entry.killTimer = setTimeout(() => this._killGroup(entry, "SIGKILL"), KILL_GRACE_MS);
      }
    }
    this.cancelDone = Promise.all(this.entries.map((entry) => entry.promise)).then(() => this.report());
    return this.cancelDone;
  }

  async wait(options: {
    handoffMarker?: string;
    cancelMarker?: string;
    signal?: AbortSignal;
    timeoutMs?: number;
  } = {}): Promise<PoolReport> {
    const handoffMarker = options.handoffMarker;
    const cancelMarker = options.cancelMarker;
    const signal = options.signal;
    let poll: any = null;
    let overall: any = null;
    let settled = false;
    let cancelStarted = false;
    const allSettled = () => this.entries.every((entry) => entry.result !== null);
    return await new Promise<PoolReport>((resolve) => {
      const cleanup = () => {
        if (poll) clearInterval(poll);
        if (overall) clearTimeout(overall);
        if (signal) signal.removeEventListener("abort", onAbort);
      };
      const finish = (report: PoolReport) => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(report);
      };
      const maybeCancel = () => {
        if (cancelStarted) return;
        cancelStarted = true;
        this.cancel().then((report) => finish(report));
      };
      const onAbort = () => maybeCancel();
      if (signal) {
        if (signal.aborted) maybeCancel();
        else signal.addEventListener("abort", onAbort, { once: true });
      }
      if (options.timeoutMs && Number.isFinite(options.timeoutMs) && options.timeoutMs > 0) {
        overall = setTimeout(() => maybeCancel(), Number(options.timeoutMs));
      }
      poll = setInterval(() => {
        if (settled) return;
        if (
          (handoffMarker && existsSync(handoffMarker)) ||
          (cancelMarker && existsSync(cancelMarker))
        ) {
          maybeCancel();
          return;
        }
        if (allSettled()) finish(this.report());
      }, 20);
      if (allSettled() && !cancelStarted) finish(this.report());
    });
  }

  async run(workers: WorkerSpec[], options: { handoffMarker?: string; cancelMarker?: string; signal?: AbortSignal; timeoutMs?: number } = {}): Promise<ChildResult[]> {
    this.start(workers);
    await this.wait(options);
    return this.results();
  }

  results(): ChildResult[] {
    return this.entries.map((entry) => entry.result as ChildResult);
  }

  report(): PoolReport {
    const now = Date.now();
    const overlaps: string[][] = [];
    for (let i = 0; i < this.entries.length; i++) {
      for (let j = i + 1; j < this.entries.length; j++) {
        const a = this.entries[i];
        const b = this.entries[j];
        if (a.startedAt === null || b.startedAt === null) continue;
        const aEnd = a.endedAt ?? now;
        const bEnd = b.endedAt ?? now;
        if (a.startedAt < bEnd && b.startedAt < aEnd) overlaps.push([a.id, b.id]);
      }
    }
    const children = this.entries.map((entry) => ({
      id: entry.id,
      role: entry.role,
      pid: entry.pid,
      status: entry.status,
      alive: entry.status === "running",
      startedAt: entry.startedAt,
      endedAt: entry.endedAt,
      exitCode: entry.exitCode,
    }));
    return {
      children,
      overlaps,
      allExited: this.entries.every((entry) => entry.status !== "running" && entry.status !== "queued"),
      results: this.entries.filter((entry) => entry.result).map((entry) => entry.result as ChildResult),
    };
  }
}

function validateDispatchRequests(
  requests: DispatchRequest[],
  options: DispatchOptions,
): { root: string; roles: Record<string, Role>; concurrency: number } {
  const root = options.root ?? defaultRoot();
  if (!Array.isArray(requests) || requests.length === 0) {
    throw new DispatchError("dispatch needs at least one request");
  }
  if (requests.length > 64) throw new DispatchError("too many dispatch requests");
  const roles = requireRoleCatalog(root);
  const requested = Number.isFinite(options.concurrency) ? Number(options.concurrency) : DEFAULT_CONCURRENCY;
  const concurrency = Math.max(1, Math.min(MAX_CONCURRENCY, Math.floor(requested)));

  for (const request of requests) {
    if (!request || typeof request !== "object") throw new DispatchError("request must be an object");
    if (typeof request.role !== "string" || !request.role) throw new DispatchError("request lacks a role");
    if (!roles[request.role]) {
      throw new DispatchError(`unknown role ${JSON.stringify(request.role)}; installed: ${Object.keys(roles).sort().join(", ")}`);
    }
    if (typeof request.task !== "string" || !request.task.trim()) throw new DispatchError("request lacks a task");
    if (request.timeout_ms !== undefined && (!Number.isFinite(request.timeout_ms) || request.timeout_ms <= 0)) {
      throw new DispatchError("timeout_ms must be a positive number");
    }
    if (request.role === "code-reviewer") requireReviewIsolated(root);
  }

  if (concurrency > 1 && requests.length > 1) {
    for (let i = 0; i < requests.length; i++) {
      const a = requests[i];
      const aTools = roles[a.role].tools;
      const aWrites = aTools.some((tool) => WRITE_TOOLS.has(tool));
      for (let j = i + 1; j < requests.length; j++) {
        const b = requests[j];
        const bTools = roles[b.role].tools;
        const bWrites = bTools.some((tool) => WRITE_TOOLS.has(tool));
        if (!aWrites || !bWrites) continue;
        const aScopes = a.scopes ?? [];
        const bScopes = b.scopes ?? [];
        if (!aScopes.length || !bScopes.length) {
          throw new DispatchError(
            "parallel writes need explicit disjoint scopes for every write-capable request",
          );
        }
        const conflicts: string[] = [];
        for (const one of aScopes) {
          for (const two of bScopes) {
            if (scopesDisjoint([one, two]).length) conflicts.push(`${one} & ${two}`);
          }
        }
        if (conflicts.length) {
          throw new DispatchError(`overlapping parallel scopes: ${conflicts.join(", ")}`);
        }
      }
    }
  }
  return { root, roles, concurrency };
}

export function makeWorkerSpec(
  request: DispatchRequest,
  index: number,
  options: DispatchOptions & { root: string; roles: Record<string, Role> },
): WorkerSpec {
  const root = options.root;
  const role = options.roles[request.role];
  if (!role) throw new DispatchError(`unknown role ${JSON.stringify(request.role)}`);
  if (request.role === "code-reviewer") requireReviewIsolated(root);
  // The child runs with --no-skills, so it gets the skill as a file to read.
  const skill = request.stack_skill ? options.skillPath?.(request.stack_skill) : "";
  if (request.stack_skill && !skill) {
    throw new DispatchError(
      `stack skill ${JSON.stringify(request.stack_skill)} is not installed in this session: ` +
        "leave stack_skill out and say so in the task",
    );
  }
  const brief = makeBrief(request.role, request.task, {
    diff: request.diff ?? "",
    scopes: request.scopes ?? [],
    files: request.files ?? [],
    stage_goal: request.stage_goal ?? "",
    decisions: request.decisions ?? "",
    stack_skill: skill,
    root,
  });
  const prompt = renderPrompt(brief);
  const pi = resolvePiCommand();
  const args = [...pi.args, ...buildPiArgs(request.role, role.tools, options.model)];
  return {
    id: `worker-${index + 1}`,
    role: request.role,
    command: pi.command,
    args,
    prompt,
    cwd: options.cwd,
    timeoutMs: request.timeout_ms ?? options.timeoutMs,
  };
}

export async function runDispatchRequests(
  requests: DispatchRequest[],
  options: DispatchOptions = {},
): Promise<ChildResult[]> {
  const checked = validateDispatchRequests(requests, options);
  const fullOptions = { ...options, ...checked };
  const specs = requests.map((request, index) => makeWorkerSpec(request, index, fullOptions));
  const pool = new WorkerPool({ concurrency: checked.concurrency, timeoutMs: options.timeoutMs });
  pool.start(specs);
  await pool.wait({ handoffMarker: options.handoffMarker, signal: options.signal });
  return pool.results();
}

export function formatResults(results: ChildResult[]): string {
  const lines: string[] = [];
  for (const result of results) {
    lines.push(`[${result.id}] ${result.role ?? "worker"}: ${result.status}`);
    if (result.error) lines.push(`error: ${result.error}`);
    if (result.status === "timeout" || result.status === "aborted") {
      lines.push(
        "Files it already wrote are still in the worktree: check git status before a retry." +
          (result.status === "timeout" ? " Set a higher timeout_ms if it needed longer." : ""),
      );
    }
    if (result.output) lines.push(result.output);
    const usage = result.usage;
    if (usage.turns || usage.input || usage.output || usage.cost) {
      lines.push(
        `usage: turns=${usage.turns} input=${usage.input} output=${usage.output} ` +
          `cacheRead=${usage.cacheRead} cacheWrite=${usage.cacheWrite} cost=${usage.cost} ` +
          `context=${usage.contextTokens}`,
      );
    }
    if (result.stderr.trim()) lines.push(`stderr: ${result.stderr.trim().slice(-600)}`);
  }
  return lines.join("\n");
}

export function roleNames(root: string = defaultRoot()): string[] {
  return Object.keys(loadRoles(root)).sort();
}
