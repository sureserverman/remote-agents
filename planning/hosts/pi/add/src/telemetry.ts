/**
 * Pi context-usage telemetry: capture ctx.getContextUsage() into a bounded,
 * atomic, private sample for the host context-usage.py override and bind a
 * session to its run only through a successful state transition, a resume of the
 * held run or an accepted handoff observed in that session.
 *
 * Deterministic helpers only; the extension entry (index.ts) supplies the Pi
 * event handlers and calls these functions.
 */
import {
  closeSync,
  constants,
  existsSync,
  fstatSync,
  fsyncSync,
  lstatSync,
  openSync,
  readdirSync,
  readSync,
  realpathSync,
  renameSync,
  statSync,
  unlinkSync,
  writeSync,
} from "node:fs";
import { spawnSync } from "node:child_process";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";

export const STORE = "plan-context.json";
export const SCHEMA = "pi-plan-context.v1";
export const BINDINGS = "plan-session-bindings.json";
export const BINDING_SCHEMA = "pi-session-bindings.v1";
export const STORE_MAX_AGE_S = 2 * 60;
export const STORE_FUTURE_S = 60;
export const MAX_BINDING_AGE_S = 12 * 3600;
export const MAX_STORE_BYTES = 64 * 1024;
export const MAX_BINDING_BYTES = 64 * 1024;
export const MAX_STATE_BYTES = 8 * 1024 * 1024;
export const MAX_ENVELOPE_BYTES = 4096;
export const PENDING_QUESTION_MAX_BYTES = 8192;
export const MAX_SESSIONS = 8;
export const MAX_BINDINGS = 32;
export const MAX_SCAN = 200;
export const DEFAULT_RESERVE_TOKENS = 16384;
export const DEFAULT_KEEP_RECENT_TOKENS = 20000;

export const GREEN_SUBJECT = /^(?:Sub-plan\s+(\d+)\s+)?Stage\s+(\d+)\s+green\b/i;

export class TelemetryError extends Error {}

export type CompactionSettings = {
  enabled: boolean;
  reserveTokens: number;
  keepRecentTokens: number;
};

export type UsageSnapshot = {
  tokens?: number | null;
  contextWindow?: number | null;
  percent?: number | null;
};

export type CaptureInput = {
  sessionId: string;
  cwd: string;
  provider?: string | null;
  modelId?: string | null;
  modelContextWindow?: number | null;
  usage?: UsageSnapshot | null;
  settings?: any;
  branchEntries?: any[];
  now?: Date;
};

export type CompactionObservation = {
  cwd: string;
  sessionId: string;
  provider?: string | null;
  modelId?: string | null;
  window?: number | null;
  settings?: any;
  tokensBefore: number;
  reason?: string | null;
  now?: Date;
};

export type BindInput = {
  cwd: string;
  sessionId: string;
  toolName: string;
  input: any;
  content?: unknown;
  isError?: boolean;
  parentToolCallId?: string;
  now?: Date;
};

function isExactInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

function nowDate(now?: Date): Date {
  return now instanceof Date ? now : new Date();
}

function stampOf(now: Date): string {
  return now.toISOString();
}

function uid(): number | undefined {
  return typeof process.getuid === "function" ? process.getuid() : undefined;
}

function realpathOrNull(path: string): string | null {
  try {
    return realpathSync(path);
  } catch {
    return null;
  }
}

function claudeDir(root: string): string | null {
  const rootReal = realpathOrNull(root);
  if (!rootReal) return null;
  const claude = join(rootReal, ".claude");
  try {
    const st = lstatSync(claude);
    if (!st.isDirectory() || st.isSymbolicLink()) return null;
    const owner = uid();
    if (owner !== undefined && st.uid !== owner) return null;
    return claude;
  } catch {
    return null;
  }
}

function safeReadText(root: string, name: string, limit: number): string | null {
  if (!name || name.includes("/") || name.includes("\\") || name.includes("\0")) return null;
  const dir = claudeDir(root);
  return dir ? readRegular(join(dir, name), limit) : null;
}

function readRegular(path: string, limit: number): string | null {
  let fd: number | undefined;
  try {
    const flags = constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK;
    fd = openSync(path, flags);
    const st = fstatSync(fd);
    const owner = uid();
    if (!st.isFile() || st.size > limit || (owner !== undefined && st.uid !== owner)) return null;
    const buf = Buffer.allocUnsafe(limit + 1);
    let used = 0;
    for (;;) {
      const n = readSync(fd, buf, used, Math.min(65536, limit + 1 - used), null);
      if (n <= 0) break;
      used += n;
      if (used > limit) return null;
    }
    return buf.subarray(0, used).toString("utf8");
  } catch {
    return null;
  } finally {
    if (fd !== undefined) {
      try {
        closeSync(fd);
      } catch {
        /* closed */
      }
    }
  }
}

function safeReadJson(root: string, name: string, limit: number): any {
  return jsonObject(safeReadText(root, name, limit));
}

function jsonObject(text: string | null): any {
  if (text === null) return null;
  try {
    const doc = JSON.parse(text);
    return doc && typeof doc === "object" ? doc : null;
  } catch {
    return null;
  }
}

function sweepTmp(dir: string, name: string): void {
  try {
    const now = Date.now();
    for (const entry of readdirSync(dir)) {
      if (!entry.startsWith(`.${name}.`) || !entry.endsWith(".tmp")) continue;
      try {
        const p = join(dir, entry);
        const st = lstatSync(p);
        if (st.isFile() && now - st.mtimeMs > 60000) unlinkSync(p);
      } catch {
        /* ignore */
      }
    }
  } catch {
    /* ignore */
  }
}

function safeWriteJson(root: string, name: string, data: unknown, limit: number): boolean {
  if (!name || name.includes("/") || name.includes("\\") || name.includes("\0")) return false;
  const dir = claudeDir(root);
  if (!dir) return false;
  const body = Buffer.from(JSON.stringify(data) + "\n", "utf8");
  if (body.length > limit) return false;
  sweepTmp(dir, name);
  const tmp = `.${name}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`;
  const tmpPath = join(dir, tmp);
  let fd: number | undefined;
  try {
    const flags =
      constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW;
    fd = openSync(tmpPath, flags, 0o600);
    let written = 0;
    while (written < body.length) {
      written += writeSync(fd, body, written, body.length - written);
    }
    fsyncSync(fd);
    closeSync(fd);
    fd = undefined;
    renameSync(tmpPath, join(dir, name));
    return true;
  } catch {
    if (fd !== undefined) {
      try {
        closeSync(fd);
      } catch {
        /* ignore */
      }
    }
    try {
      unlinkSync(tmpPath);
    } catch {
      /* ignore */
    }
    return false;
  }
}

export function readStore(root: string): any {
  const doc = safeReadJson(root, STORE, MAX_STORE_BYTES);
  if (!doc || typeof doc !== "object" || !doc.sessions || typeof doc.sessions !== "object"
      || Array.isArray(doc.sessions)) {
    return null;
  }
  return doc;
}

export function writeStore(root: string, store: any): boolean {
  return safeWriteJson(root, STORE, store, MAX_STORE_BYTES);
}

export function readBindings(root: string): any {
  const doc = safeReadJson(root, BINDINGS, MAX_BINDING_BYTES);
  if (!doc || doc.schema !== BINDING_SCHEMA || !doc.bindings
      || typeof doc.bindings !== "object" || Array.isArray(doc.bindings)) {
    return null;
  }
  return doc;
}

export function writeBindings(root: string, doc: any): boolean {
  return safeWriteJson(root, BINDINGS, doc, MAX_BINDING_BYTES);
}

/** Hardened bounded private reader/writer for sibling adapters in this package. */
export function readClaudeJson(root: string, name: string, limit = MAX_STORE_BYTES): any {
  return safeReadJson(root, name, limit);
}

export function writeClaudeJson(root: string, name: string, data: unknown, limit = MAX_STORE_BYTES): boolean {
  return safeWriteJson(root, name, data, limit);
}

export function pathExists(path: string): boolean {
  try {
    lstatSync(path);
    return true;
  } catch {
    return false;
  }
}

export function pendingQuestionForSession(cwd: string, sessionId: string): boolean {
  if (!sessionId) return false;
  const doc = safeReadJson(cwd, "pending-question.json", PENDING_QUESTION_MAX_BYTES);
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return false;
  return doc.status === "pending" && doc.session_id === sessionId;
}

export function clearPendingQuestion(cwd: string, sessionId?: string): boolean {
  const dir = claudeDir(cwd);
  if (!dir) return false;
  try {
    const path = join(dir, "pending-question.json");
    if (sessionId) {
      const doc = safeReadJson(cwd, "pending-question.json", PENDING_QUESTION_MAX_BYTES);
      if (!doc || typeof doc !== "object" || Array.isArray(doc)
          || typeof doc.session_id !== "string" || doc.session_id !== sessionId) {
        return false;
      }
    }
    const st = lstatSync(path);
    if (!st.isFile() || st.isSymbolicLink()) return false;
    unlinkSync(path);
    return true;
  } catch {
    return false;
  }
}

export function gitInfo(cwd: string): { root: string; branch: string; head: string } | null {
  const run = (args: string[]) => spawnSync("git", ["-C", cwd, ...args], {
    encoding: "utf8",
    timeout: 5000,
    windowsHide: true,
  });
  const top = run(["rev-parse", "--show-toplevel"]);
  if (top.status !== 0) return null;
  const root = realpathOrNull(String(top.stdout || "").trim());
  if (!root) return null;
  const branch = run(["rev-parse", "--abbrev-ref", "HEAD"]);
  if (branch.status !== 0) return null;
  const branchName = String(branch.stdout || "").trim();
  if (!branchName || branchName === "HEAD") return null;
  const head = run(["rev-parse", "--verify", "HEAD"]);
  if (head.status !== 0) return null;
  const headSha = String(head.stdout || "").trim();
  if (!headSha) return null;
  return { root, branch: branchName, head: headSha };
}

export function runState(root: string): any {
  const doc = safeReadJson(root, "plan-progress.json", MAX_STATE_BYTES);
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  const owner = doc.owner && typeof doc.owner === "object" ? doc.owner : {};
  const runId = doc.run_id;
  const revision = doc.revision;
  if (typeof runId !== "string" || !runId || !isExactInt(revision) || revision < 0) return null;
  if (typeof owner.root !== "string" || typeof owner.branch !== "string" || !owner.branch) return null;
  const rootReal = realpathOrNull(root);
  const ownerRoot = realpathOrNull(owner.root);
  if (!rootReal || !ownerRoot || rootReal !== ownerRoot) return null;
  const receipts = doc.receipts;
  if (!receipts || typeof receipts !== "object" || Array.isArray(receipts)) return null;
  const ok = Object.values(receipts).some((entry: any) =>
    entry && typeof entry === "object" && entry.receipt && typeof entry.receipt === "object"
    && entry.receipt.status === "ok" && entry.receipt.run_id === runId);
  if (!ok) return null;
  return { run_id: runId, revision, branch: owner.branch, root: rootReal };
}

function modelKey(provider: unknown, id: unknown): string | null {
  if (typeof provider !== "string" || !provider || typeof id !== "string" || !id) return null;
  return `${provider}/${id}`;
}

export function resolveCompaction(settings: any, model: { provider?: string | null; id?: string | null } | null | undefined): { ok: boolean; reason?: string; enabled?: boolean; reserveTokens?: number; keepRecentTokens?: number } {
  const compaction = settings && typeof settings === "object"
    && settings.compaction && typeof settings.compaction === "object"
    ? settings.compaction : {};
  let enabled = true;
  if (compaction.enabled !== undefined) {
    if (typeof compaction.enabled !== "boolean") {
      return { ok: false, reason: `invalid compaction.enabled setting: ${String(compaction.enabled)}` };
    }
    enabled = compaction.enabled;
  }
  const key = modelKey(model?.provider, model?.id);
  const overrides = compaction.modelOverrides !== undefined ? compaction.modelOverrides : {};
  if (overrides === null || typeof overrides !== "object" || Array.isArray(overrides)) {
    return { ok: false, reason: "invalid compaction.modelOverrides setting" };
  }
  const entry = key && Object.prototype.hasOwnProperty.call(overrides, key) ? overrides[key] : undefined;
  if (entry !== undefined && (entry === null || typeof entry !== "object" || Array.isArray(entry))) {
    return { ok: false, reason: `invalid compaction.modelOverrides["${key}"] setting` };
  }
  const resolveToken = (field: string, fallback: number): { ok: boolean; value?: number; reason?: string } => {
    for (const value of [entry ? entry[field] : undefined, compaction[field]]) {
      if (value === undefined) continue;
      if (!isExactInt(value) || value < 0) {
        const where = value === (entry ? entry[field] : undefined) && entry
          ? `compaction.modelOverrides["${key}"].${field}` : `compaction.${field}`;
        return { ok: false, reason: `invalid ${where} setting: ${String(value)}` };
      }
      return { ok: true, value };
    }
    return { ok: true, value: fallback };
  };
  const reserve = resolveToken("reserveTokens", DEFAULT_RESERVE_TOKENS);
  if (!reserve.ok) return { ok: false, reason: reserve.reason };
  const keep = resolveToken("keepRecentTokens", DEFAULT_KEEP_RECENT_TOKENS);
  if (!keep.ok) return { ok: false, reason: keep.reason };
  return { ok: true, enabled, reserveTokens: reserve.value, keepRecentTokens: keep.value };
}

export function calculateContextTokens(usage: any): number {
  if (!usage || typeof usage !== "object") return 0;
  const total = usage.totalTokens;
  if (typeof total === "number" && Number.isFinite(total) && total > 0) return total;
  return ["input", "output", "cacheRead", "cacheWrite"]
    .reduce((sum, key) => sum + (Number.isFinite(usage[key]) ? Number(usage[key]) : 0), 0);
}

function validAssistantUsage(message: any): any | null {
  if (!message || message.role !== "assistant") return null;
  if (message.stopReason === "aborted" || message.stopReason === "error") return null;
  const usage = message.usage;
  if (!usage || typeof usage !== "object") return null;
  return calculateContextTokens(usage) > 0 ? usage : null;
}

export function classifyUsageSource(branchEntries: any[], usage: UsageSnapshot | null | undefined): "actual" | "estimated" | "null" {
  if (!usage || typeof usage.tokens !== "number" || !Number.isFinite(usage.tokens) || usage.tokens <= 0) {
    return "null";
  }
  const entries = Array.isArray(branchEntries) ? branchEntries : [];
  let start = 0;
  for (let i = entries.length - 1; i >= 0; i--) {
    if (entries[i] && entries[i].type === "compaction") {
      start = i + 1;
      break;
    }
  }
  let lastUsage: any = null;
  for (let i = start; i < entries.length; i++) {
    const entry = entries[i];
    if (!entry || entry.type !== "message") continue;
    const found = validAssistantUsage(entry.message);
    if (found) lastUsage = found;
  }
  if (!lastUsage) return "estimated";
  return calculateContextTokens(lastUsage) === usage.tokens ? "actual" : "estimated";
}

export function compareThreshold(
  compaction: { enabled?: boolean; reserveTokens?: number },
  window: number | null | undefined,
  observed: number,
  reason?: string | null,
): { expected: number | null; observed: number; delta: number | null; agrees: boolean | null } {
  const enabled = compaction.enabled !== false;
  const expected = enabled && isExactInt(window) && (window as number) > 0 && isExactInt(compaction.reserveTokens)
    ? (window as number) - (compaction.reserveTokens as number) : null;
  if (expected === null || expected <= 0) {
    return { expected: null, observed, delta: null, agrees: null };
  }
  const automatic = reason !== "manual";
  if (!automatic) return { expected, observed, delta: observed - expected, agrees: null };
  return {
    expected,
    observed,
    delta: observed - expected,
    agrees: observed >= expected && observed <= (window as number),
  };
}

export function switchSession(input: { cwd: string; sessionId: string; reason?: string; now?: Date }): boolean {
  const git = gitInfo(input.cwd);
  if (!git) return false;
  const now = nowDate(input.now);
  const stamp = stampOf(now);
  const store = readStore(git.root);
  if (!store || store.schema !== SCHEMA || !store.sessions
      || typeof store.sessions !== "object" || Array.isArray(store.sessions)) {
    return false;
  }
  store.schema = SCHEMA;
  store.project_root = git.root;
  for (const [sid, entry] of Object.entries(store.sessions)) {
    if (sid === input.sessionId || !entry || typeof entry !== "object") continue;
    (entry as any).enabled = false;
    (entry as any).disabled = true;
    (entry as any).tokens = null;
    (entry as any).usage_source = "null";
    (entry as any).updated = stamp;
    (entry as any).changed = stamp;
    (entry as any).disabled_reason = input.reason || "session switched";
  }
  store.active_session = input.sessionId;
  return writeStore(git.root, store);
}

export function invalidateSession(input: {
  cwd?: string;
  root?: string;
  sessionId: string;
  reason: string;
  now?: Date;
}): boolean {
  let root: string | null = null;
  if (input.cwd) {
    const git = gitInfo(input.cwd);
    if (git) root = git.root;
  }
  if (!root && input.root) root = realpathOrNull(input.root);
  if (!root) return false;
  const now = nowDate(input.now);
  const stamp = stampOf(now);
  const store = readStore(root);
  if (!store || store.schema !== SCHEMA || !store.sessions
      || typeof store.sessions !== "object" || Array.isArray(store.sessions)) {
    return false;
  }
  const prev = store.sessions[input.sessionId];
  if (!prev || typeof prev !== "object") return false;
  const entry = prev;
  entry.session_id = input.sessionId;
  entry.root_session_id = input.sessionId;
  entry.project_root = root;
  entry.enabled = false;
  entry.disabled = true;
  entry.tokens = null;
  entry.usage_source = "null";
  entry.disabled_reason = input.reason;
  entry.updated = stamp;
  entry.changed = stamp;
  store.sessions[input.sessionId] = entry;
  store.active_session = input.sessionId;
  store.project_root = root;
  store.schema = SCHEMA;
  return writeStore(root, store);
}

function greensBetween(root: string, oldHead: string | null, newHead: string): Array<{ sub_plan: number | null; stage: number }> | null {
  const run = (args: string[]) => spawnSync("git", ["-C", root, ...args], {
    encoding: "utf8",
    timeout: 5000,
    windowsHide: true,
  });
  let subjects: string[] | null = null;
  if (oldHead) {
    const anc = run(["merge-base", "--is-ancestor", oldHead, newHead]);
    if (anc.error || (anc.status !== 0 && anc.status !== 1)) return null;
    if (anc.status === 0) {
      const log = run(["log", "--reverse", `--max-count=${MAX_SCAN}`, "--format=%s", `${oldHead}..${newHead}`]);
      if (log.error || log.status !== 0) return null;
      subjects = String(log.stdout || "").split(/\r?\n/).filter(Boolean);
    }
  }
  if (subjects === null) {
    const log = run(["log", "-1", "--format=%s", newHead]);
    if (log.error || log.status !== 0) return null;
    subjects = String(log.stdout || "").split(/\r?\n/).slice(0, 1).filter(Boolean);
  }
  const out: Array<{ sub_plan: number | null; stage: number }> = [];
  for (const subject of subjects) {
    const m = GREEN_SUBJECT.exec(subject);
    if (m) out.push({ sub_plan: m[1] ? Number(m[1]) : null, stage: Number(m[2]) });
  }
  return out;
}

function addGreens(
  existing: any[],
  found: Array<{ sub_plan: number | null; stage: number }>,
  tokens: number,
  base: number,
  compacted: boolean,
): { greens: any[]; added: boolean } {
  const out = Array.isArray(existing) ? existing.filter((g) => g && typeof g === "object").map((g) => ({ ...g })) : [];
  const added: any[] = [];
  for (const item of found) {
    const last = out.length ? out[out.length - 1] : null;
    if (last && last.sub_plan === item.sub_plan && last.stage === item.stage) continue;
    const entry = {
      sub_plan: item.sub_plan,
      stage: item.stage,
      cost: null as number | null,
      from: base,
      at: tokens,
      after_compaction: false,
    };
    out.push(entry);
    added.push(entry);
  }
  if (added.length) {
    added[added.length - 1].cost = tokens - base;
    added[added.length - 1].after_compaction = Boolean(compacted);
  }
  return { greens: out.slice(-64), added: added.length > 0 };
}

function modelFields(input: { provider?: string | null; modelId?: string | null; model?: string | null }): {
  provider: string | null;
  modelId: string | null;
  model: string | null;
} {
  const provider = typeof input.provider === "string" && input.provider.trim() ? input.provider.trim() : null;
  const modelId = typeof input.modelId === "string" && input.modelId.trim() ? input.modelId.trim() : null;
  let model = typeof input.model === "string" && input.model.trim() ? input.model.trim() : null;
  if (provider && modelId) model = `${provider}/${modelId}`;
  else if (!model && modelId) model = modelId;
  return { provider, modelId, model };
}

export function observeCompaction(input: CompactionObservation): { written: boolean; expected: number | null; delta: number | null; agrees: boolean | null; reason?: string } {
  const git = gitInfo(input.cwd);
  if (!git) return { written: false, expected: null, delta: null, agrees: null, reason: "not a git worktree" };
  const root = git.root;
  const now = nowDate(input.now);
  const stamp = stampOf(now);
  const model = modelFields({
    provider: input.provider,
    modelId: input.modelId,
  });
  if (!model.model) {
    return { written: false, expected: null, delta: null, agrees: null, reason: "no active model" };
  }
  const existing = readStore(root);
  const store = existing && existing.schema === SCHEMA && existing.sessions
    && typeof existing.sessions === "object" && !Array.isArray(existing.sessions)
    ? existing : { schema: SCHEMA, project_root: root, sessions: {} };
  const prev = store.sessions[input.sessionId];
  const entry = prev && typeof prev === "object" ? prev : {
    session_id: input.sessionId,
    root_session_id: input.sessionId,
    project_root: root,
    changed: stamp,
    base: null,
    greens: [],
    head: git.head,
    compacted: false,
  };
  const window = isExactInt(input.window) && (input.window as number) > 0
    ? Number(input.window)
    : isExactInt(entry.window) && entry.window > 0 ? Number(entry.window)
      : isExactInt(entry.context_window) && entry.context_window > 0 ? Number(entry.context_window) : null;
  const comp = resolveCompaction(input.settings, { provider: model.provider, id: model.modelId });
  const cmp = compareThreshold(
    comp.ok ? { enabled: comp.enabled, reserveTokens: comp.reserveTokens } : {},
    window,
    input.tokensBefore,
    input.reason || null,
  );
  const state = runState(root);
  Object.assign(entry, {
    session_id: input.sessionId,
    root_session_id: input.sessionId,
    enabled: true,
    tokens: null,
    usage_source: "null",
    window,
    limit: null,
    provider: model.provider ?? entry.provider ?? null,
    model_id: model.modelId ?? entry.model_id ?? null,
    model: model.model ?? entry.model ?? null,
    context_window: window,
    project_root: root,
    branch: git.branch,
    run_id: state ? state.run_id : null,
    revision: state ? state.revision : null,
    head: entry.head || git.head,
    observed_threshold: input.tokensBefore,
    compaction_reason: input.reason ?? null,
    threshold_expected: cmp.expected,
    threshold_delta: cmp.delta,
    threshold_agrees: cmp.agrees,
    compaction_enabled: comp.ok ? Boolean(comp.enabled) : null,
    reserve_tokens: comp.ok ? comp.reserveTokens : null,
    updated: stamp,
    changed: stamp,
  });
  entry.enabled = true;
  entry.usage_source = "null";
  delete entry.disabled;
  delete entry.disabled_reason;
  delete entry.error;
  store.sessions[input.sessionId] = entry;
  store.active_session = input.sessionId;
  store.schema = SCHEMA;
  store.project_root = root;
  const written = writeStore(root, store);
  return { written, expected: cmp.expected, delta: cmp.delta, agrees: cmp.agrees };
}

export function captureSample(input: CaptureInput): { written: boolean; reason?: string; entry?: any } {
  const git = gitInfo(input.cwd);
  if (!git) return { written: false, reason: "not a git worktree" };
  const root = git.root;
  const now = nowDate(input.now);
  const stamp = stampOf(now);
  const model = modelFields({ provider: input.provider, modelId: input.modelId });
  const comp = resolveCompaction(input.settings, {
    provider: model.provider,
    id: model.modelId,
  });
  const old = readStore(root);
  const store = old && old.schema === SCHEMA && old.sessions
    && typeof old.sessions === "object" && !Array.isArray(old.sessions)
    ? old : { schema: SCHEMA, project_root: root, sessions: {} };
  const prev = store.sessions[input.sessionId];
  const entry = prev && typeof prev === "object" ? { ...prev } : {
    session_id: input.sessionId,
    root_session_id: input.sessionId,
    project_root: root,
    changed: stamp,
    base: null,
    greens: [],
    head: git.head,
    compacted: false,
  };
  const state = runState(root);
  let window: number | null = null;
  if (isExactInt(input.usage?.contextWindow) && (input.usage!.contextWindow as number) > 0) {
    window = Number(input.usage!.contextWindow);
  } else if (isExactInt(input.modelContextWindow) && (input.modelContextWindow as number) > 0) {
    window = Number(input.modelContextWindow);
  } else if (isExactInt(prev?.window) && prev.window > 0) {
    window = Number(prev.window);
  }
  let tokens: number | null = null;
  if (input.usage && typeof input.usage.tokens === "number"
      && Number.isFinite(input.usage.tokens) && isExactInt(input.usage.tokens)
      && input.usage.tokens >= 0) {
    tokens = input.usage.tokens;
  }
  const source = tokens === null || tokens <= 0
    ? "null"
    : classifyUsageSource(input.branchEntries ?? [], input.usage ?? null);
  let error: string | null = null;
  if (!model.model) error = "no active model";
  else if (!comp.ok) error = comp.reason || "invalid compaction settings";
  else if (tokens === null) error = input.usage ? "context tokens are null or not an exact integer" : "context usage unavailable";
  else if (source === "null") error = "context tokens are zero or not a measurable usage";
  else if (window === null) error = "no positive context window";
  else if (comp.enabled && (window - (comp.reserveTokens as number)) <= 0) {
    error = "compaction reserveTokens leaves no positive limit";
  }
  let limit: number | null = null;
  if (comp.ok && comp.enabled && window !== null) {
    const candidate = window - (comp.reserveTokens as number);
    if (candidate > 0 && candidate <= window) limit = candidate;
  }
  // Keep the existing stage-cost ledger across captures.
  let changed = stamp;
  let base = isExactInt(entry.base) ? entry.base : tokens;
  let compacted = Boolean(entry.compacted);
  let greens = Array.isArray(entry.greens) ? entry.greens : [];
  if (tokens !== null && prev && isExactInt(prev.tokens) && isExactInt(entry.base)) {
    if (tokens < Number(prev.tokens)) {
      base = tokens;
      compacted = true;
    }
    if (tokens !== Number(prev.tokens)) changed = stamp;
    else changed = typeof entry.changed === "string" ? entry.changed : stamp;
    if (git.head && entry.head && entry.head !== git.head) {
      const found = greensBetween(root, String(entry.head), git.head);
      if (found !== null) {
        const added = addGreens(
          greens,
          found,
          tokens,
          base === null ? tokens : Number(base),
          compacted,
        );
        if (added.added) {
          greens = added.greens;
          base = tokens;
          compacted = false;
        }
        entry.head = git.head;
      }
    } else if (!entry.head) {
      entry.head = git.head;
    }
    if (greens.length) {
      entry.greens = greens;
      entry.base = base;
      if (compacted) entry.compacted = true;
      else delete entry.compacted;
    }
  } else if (tokens !== null) {
    base = tokens;
    changed = stamp;
    compacted = Boolean(prev && prev.tokens === null);
    const prevHead = typeof entry.head === "string" && entry.head ? entry.head : null;
    if (prevHead && git.head && prevHead !== git.head) {
      const found = greensBetween(root, prevHead, git.head);
      if (found === null) {
        entry.head = prevHead;
      } else {
        const added = addGreens(greens, found, tokens, tokens, true);
        if (added.added) {
          greens = added.greens;
          base = tokens;
          compacted = true;
        }
        entry.head = git.head;
      }
    } else if (!prevHead) {
      entry.head = git.head;
    }
    entry.base = tokens;
    entry.greens = greens.length ? greens : [];
    if (compacted) entry.compacted = true;
    else delete entry.compacted;
  }
  Object.assign(entry, {
    session_id: input.sessionId,
    root_session_id: input.sessionId,
    enabled: !error,
    tokens,
    window,
    limit,
    usage_source: source,
    percent: typeof input.usage?.percent === "number" && Number.isFinite(input.usage.percent)
      ? input.usage.percent : null,
    provider: model.provider,
    model_id: model.modelId,
    model: model.model,
    context_window: window,
    reserve_tokens: comp.ok ? comp.reserveTokens : null,
    keep_recent_tokens: comp.ok ? comp.keepRecentTokens : null,
    compaction_enabled: comp.ok ? Boolean(comp.enabled) : null,
    project_root: root,
    branch: git.branch,
    run_id: state ? state.run_id : null,
    revision: state ? state.revision : null,
    head: entry.head || git.head,
    updated: stamp,
    changed,
    base,
    greens,
  });
  if (compacted) entry.compacted = true;
  else delete entry.compacted;
  if (error) {
    entry.enabled = false;
    entry.disabled = true;
    entry.usage_source = "null";
    entry.tokens = null;
    entry.error = error;
  } else {
    delete entry.disabled;
    delete entry.error;
  }
  store.sessions[input.sessionId] = entry;
  const keep = Object.keys(store.sessions)
    .sort((a, b) => String(store.sessions[b]?.updated || "").localeCompare(String(store.sessions[a]?.updated || "")))
    .slice(0, MAX_SESSIONS);
  store.sessions = Object.fromEntries(keep.map((sid) => [sid, store.sessions[sid]]));
  store.active_session = input.sessionId;
  store.schema = SCHEMA;
  store.project_root = root;
  const written = writeStore(root, store);
  return written ? { written: true, entry } : { written: false, reason: "store write refused" };
}

function shellTokens(text: string): string[] | null {
  const tokens: string[] = [];
  let current = "";
  let quote: string | null = null;
  let hadToken = false;
  const push = () => {
    if (hadToken || current) tokens.push(current);
    current = "";
    hadToken = false;
  };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote === "'") {
      if (ch === "'") quote = null;
      else current += ch;
      hadToken = true;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
      } else if (ch === "\\") {
        if (i + 1 < text.length && "\"\\$`\n".includes(text[i + 1])) {
          if (text[i + 1] !== "\n") current += text[i + 1];
          i++;
        } else {
          current += ch;
        }
      } else current += ch;
      hadToken = true;
      continue;
    }
    if (ch === "\\") {
      if (i + 1 < text.length) {
        if (text[i + 1] !== "\n") {
          current += text[i + 1];
          hadToken = true;
        }
        i++;
      }
      continue;
    }
    if (ch === "$" && text[i + 1] === "(") {
      let depth = 0;
      let j = i + 1;
      for (; j < text.length; j++) {
        if (text[j] === "(") depth++;
        else if (text[j] === ")") {
          depth--;
          if (depth === 0) break;
        }
      }
      if (j >= text.length) return null;
      current += text.slice(i, j + 1);
      hadToken = true;
      i = j;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      hadToken = true;
      continue;
    }
    if (ch === ">" || ch === "<" || (ch === "&" && text[i + 1] === ">")) {
      if (/^\d+$/.test(current)) {
        current = "";
        hadToken = false;
      } else {
        push();
      }
      while (i < text.length && "<>&".includes(text[i])) i++;
      while (i < text.length && (text[i] === " " || text[i] === "\t")) i++;
      if (i < text.length) {
        if (text[i] === "'" || text[i] === '"') {
          const q = text[i++];
          while (i < text.length && text[i] !== q) {
            if (q === '"' && text[i] === "\\") i += 2;
            else i++;
          }
          if (i < text.length) i++;
        } else {
          while (i < text.length && !/[\s|&;(){}<>]/.test(text[i])) i++;
        }
      }
      i--;
      continue;
    }
    if (ch === "\n") {
      push();
      tokens.push(";");
      continue;
    }
    if ("|&;(){}".includes(ch)) {
      push();
      tokens.push(ch);
      continue;
    }
    if (/\s/.test(ch)) {
      push();
      continue;
    }
    current += ch;
    hadToken = true;
  }
  if (quote !== null) return null;
  push();
  return tokens;
}

function stripHeredocs(command: string): string {
  const lines = command.split("\n");
  const out: string[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const markers: Array<{ stripTabs: boolean; delimiter: string }> = [];
    let cleaned = line;
    const re = /(?<!<)<<(-?)\s*(?:'([^']+)'|"([^"]+)"|\\?([A-Za-z_][A-Za-z0-9_]*))/g;
    let match: RegExpExecArray | null;
    const starts: Array<{ index: number; length: number }> = [];
    while ((match = re.exec(line)) !== null) {
      markers.push({
        stripTabs: match[1] === "-",
        delimiter: match[2] || match[3] || match[4],
      });
      starts.push({ index: match.index, length: match[0].length });
    }
    if (starts.length) {
      let res = "";
      let at = 0;
      for (const s of starts) {
        res += line.slice(at, s.index);
        at = s.index + s.length;
      }
      res += line.slice(at);
      cleaned = res;
    }
    out.push(cleaned);
    i++;
    for (const marker of markers) {
      while (i < lines.length) {
        const candidate = marker.stripTabs ? lines[i].replace(/^\t+/, "") : lines[i];
        i++;
        if (candidate === marker.delimiter) break;
      }
    }
  }
  return out.join("\n");
}

function isPythonToken(token: string): boolean {
  const base = basename(token);
  return base === "python" || base === "python3" || /^python3\.\d+$/.test(base);
}

function consumePlanStateOption(
  args: string[],
  index: number,
  out: { repo: string | null; expected: string | null; op_id: string | null },
  seen: Set<string>,
): number {
  const arg = args[index];
  const fields: Array<[keyof typeof out, string]> = [
    ["repo", "--repo"],
    ["expected", "--expected-revision"],
    ["op_id", "--operation-id"],
  ];
  for (const [key, flag] of fields) {
    if (arg === flag) {
      if (index + 1 >= args.length || seen.has(key)) return -1;
      out[key] = args[index + 1];
      seen.add(key);
      return 2;
    }
    if (arg.startsWith(flag + "=")) {
      if (seen.has(key)) return -1;
      out[key] = arg.slice(flag.length + 1);
      seen.add(key);
      return 1;
    }
  }
  if (arg.startsWith("-")) return -1;
  return 0;
}

const SHELL_VALUE = /\$\([^()]*\)|`[^`]*`|\$\{[^}]*\}|\$\w+/;

/** The receipt id a flag names. The shell fills `$...` parts in before plan-state.py sees
 *  them, so only the fixed parts are compared; an id with no fixed part names nothing. */
function opIdMatches(flag: string, actual: string): boolean {
  if (flag === actual) return true;
  const fixed = flag.split(SHELL_VALUE);
  if (fixed.length < 2 || !fixed.some((part) => /\w/.test(part))) return false;
  const pattern = fixed.map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(".+");
  return new RegExp(`^${pattern}$`).test(actual);
}

function parseTransitionFlags(
  rest: string[],
): { repo: string | null; expected: number | null; op_id: string } | "skip" | null {
  const out: { repo: string | null; expected: string | null; op_id: string | null } = {
    repo: null,
    expected: null,
    op_id: null,
  };
  const seen = new Set<string>();
  let i = 0;
  let opSeen = false;
  while (i < rest.length) {
    const arg = rest[i];
    if (!opSeen && arg === "transition") {
      opSeen = true;
      i++;
      continue;
    }
    const consumed = consumePlanStateOption(rest, i, out, seen);
    if (consumed < 0) {
      if (!opSeen) return "skip";
      return null;
    }
    if (consumed > 0) {
      i += consumed;
      continue;
    }
    if (!opSeen) return "skip";
    return null;
  }
  if (!opSeen) return "skip";
  if (!out.op_id || out.op_id.includes("\0")) return null;
  if (out.expected === null) return null;
  // A revision held in a shell value is unknown here; the receipt still has to match.
  if (SHELL_VALUE.test(out.expected)) return { repo: out.repo, expected: null, op_id: out.op_id };
  if (!/^\d+$/.test(out.expected)) return null;
  const expected = Number(out.expected);
  if (!Number.isSafeInteger(expected) || expected < 0) return null;
  return { repo: out.repo, expected, op_id: out.op_id };
}

export function parseTransitionCommand(command: string): { repo: string | null; expected: number | null; op_id: string } | null {
  if (typeof command !== "string" || !command.trim() || command.length > 64 * 1024) return null;
  const cleaned = stripHeredocs(command).replace(/\\\r?\n/g, "");
  const tokens = shellTokens(cleaned);
  if (!tokens || tokens.length > 2000) return null;
  const segments: string[][] = [];
  let current: string[] = [];
  const isSep = (tok: string) => tok.length > 0 && /^[|&;(){}]+$/.test(tok);
  for (const tok of tokens) {
    if (isSep(tok)) {
      if (current.length) segments.push(current);
      current = [];
    } else {
      current.push(tok);
    }
  }
  if (current.length) segments.push(current);
  let found: { repo: string | null; expected: number | null; op_id: string } | null = null;
  for (const segment of segments) {
    let i = 0;
    while (i < segment.length) {
      const tok = segment[i];
      if (/^[A-Za-z_][A-Za-z0-9_]*=.*$/.test(tok)) {
        i++;
        continue;
      }
      const base = basename(tok);
      if (["env", "exec", "command", "nohup", "time"].includes(base)) {
        i++;
        if (base === "env") {
          while (i < segment.length && (segment[i].startsWith("-") || /^[A-Za-z_][A-Za-z0-9_]*=.*$/.test(segment[i]))) i++;
        }
        continue;
      }
      break;
    }
    if (i >= segment.length) continue;
    if (!isPythonToken(segment[i])) continue;
    let j = i + 1;
    let invalid = false;
    while (j < segment.length && segment[j].startsWith("-")) {
      const tok = segment[j];
      if (tok === "-" || tok.startsWith("--")) {
        invalid = true;
        break;
      }
      if (tok === "-W" || tok === "-X") {
        if (j + 1 >= segment.length) {
          invalid = true;
          break;
        }
        j += 2;
        continue;
      }
      if (tok.startsWith("-W") || tok.startsWith("-X")) {
        j++;
        continue;
      }
      if (/^-[bBdEiIOPqsSuxR]+$/.test(tok)) {
        j++;
        continue;
      }
      invalid = true;
      break;
    }
    if (invalid) continue; // another Python command, such as python3 -m unittest
    if (j >= segment.length || basename(segment[j]) !== "plan-state.py") continue;
    const parsed = parseTransitionFlags(segment.slice(j + 1));
    if (parsed === null) return null;
    if (parsed === "skip") continue;
    found = parsed;
  }
  return found;
}

function nearestState(cwd: string): { root: string; statePath: string } | null {
  let dir = resolve(cwd);
  for (;;) {
    const statePath = join(dir, ".claude", "plan-progress.json");
    if (existsSync(statePath)) return { root: dir, statePath };
    const parent = dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

/** A receipt that shows its session runs the plan: a transition, or taking the run off hold. */
function takesRun(receipt: any): boolean {
  return receipt?.operation === "transition"
    || (receipt?.operation === "set-blocker"
        && (receipt.disposition === "working" || receipt.disposition === "repairing"));
}

/** The receipts plan-state.py printed in this result: whole lines only, so a receipt quoted
 *  inside a printed state file does not count. */
function printedReceipts(content: unknown): any[] {
  if (!Array.isArray(content)) return [];
  const found: any[] = [];
  for (const part of content) {
    if (part?.type !== "text" || typeof part.text !== "string") continue;
    for (const line of part.text.split("\n")) {
      if (!line.startsWith("{") || line.length > 4096 || !line.includes('"operation"')) continue;
      try {
        const row = JSON.parse(line);
        if (takesRun(row) && row.status === "ok"
            && typeof row.operation_id === "string") found.push(row);
      } catch {
        /* not a receipt */
      }
    }
  }
  return found;
}

const ACCEPT_COMMAND = /handoff-envelope\.py["']?\s+accept\b/;
const ACCEPTED_PATH = /^(\/.+)\/\.claude\/handoffs\/(h-[0-9a-f]{20})\.accepted\.json$/;

/** The plan of the handoff this call accepted, or null. `accept` prints the outcome's path
 *  only when it wrote it, so another session's accept is never taken for this one. */
function acceptedPlan(command: string, content: unknown): string | null {
  if (!ACCEPT_COMMAND.test(command) || !Array.isArray(content)) return null;
  for (const part of content) {
    if (part?.type !== "text" || typeof part.text !== "string") continue;
    for (const line of part.text.split("\n")) {
      const match = line.length <= 4096 ? ACCEPTED_PATH.exec(line.trimEnd()) : null;
      if (!match) continue;
      const doc = jsonObject(readRegular(line.trimEnd(), MAX_ENVELOPE_BYTES));
      if (doc?.event === "HANDOFF_ACCEPTED" && doc.handoff_id === match[2]
          && typeof doc.plan === "string") return realpathOrNull(doc.plan) ?? doc.plan;
    }
  }
  return null;
}

export function bindFromToolResult(input: BindInput): { bound: boolean; reason?: string; root?: string; run_id?: string; revision?: number; branch?: string } {
  if (input.toolName !== "bash") return { bound: false, reason: "not a bash call" };
  // A printed receipt proves the transition even when a later command in the call failed.
  const printed = printedReceipts(input.content);
  const given = input.input && typeof input.input === "object" ? input.input.command : null;
  const command = typeof given === "string" ? given : "";
  const accepted = acceptedPlan(command, input.content);
  if (input.isError && !printed.length && !accepted) return { bound: false, reason: "tool call failed" };
  if (input.parentToolCallId) return { bound: false, reason: "nested tool call" };
  const parsed = parseTransitionCommand(command);
  if (!parsed && !printed.length && !accepted) {
    return { bound: false, reason: "not a transition, a resume or an accepted handoff" };
  }
  const cwd = realpathOrNull(String(input.cwd || ""));
  if (!cwd || !statSync(cwd).isDirectory()) return { bound: false, reason: "cwd is not a directory" };
  let root: string | null = null;
  if (parsed && parsed.repo !== null) {
    const target = isAbsolute(parsed.repo) ? parsed.repo : resolve(cwd, parsed.repo);
    const real = realpathOrNull(target);
    if (real) {
      try {
        if (statSync(real).isDirectory()) root = real;
      } catch {
        root = null;
      }
    }
  }
  if (!root) {
    const nearest = nearestState(cwd);
    if (nearest) root = realpathOrNull(nearest.root);
  }
  if (!root) return { bound: false, reason: "no run state at the target repository" };
  const stateDoc = safeReadJson(root, "plan-progress.json", MAX_STATE_BYTES);
  if (!stateDoc || typeof stateDoc !== "object") return { bound: false, reason: "state unreadable" };
  const owner = stateDoc.owner && typeof stateDoc.owner === "object" ? stateDoc.owner : {};
  const runId = stateDoc.run_id;
  const revision = stateDoc.revision;
  const branch = owner.branch;
  const ownerRoot = owner.root;
  if (typeof runId !== "string" || !runId || !isExactInt(revision) || revision < 0
      || typeof branch !== "string" || !branch || typeof ownerRoot !== "string") {
    return { bound: false, reason: "state lacks owned run details" };
  }
  const ownerReal = realpathOrNull(ownerRoot);
  if (!ownerReal || ownerReal !== root) return { bound: false, reason: "state owner root differs" };
  const adopted = accepted !== null && typeof stateDoc.plan === "string"
    && (stateDoc.disposition === "working" || stateDoc.disposition === "repairing")
    && (realpathOrNull(resolve(root, stateDoc.plan)) ?? resolve(root, stateDoc.plan)) === accepted;
  const shown = printed.filter((row) => row.run_id === runId && row.revision === revision);
  if (input.isError && !shown.length && !adopted) return { bound: false, reason: "tool call failed" };
  if (!adopted) {
    if (!shown.length && (!parsed || (parsed.expected !== null && parsed.expected + 1 !== revision))) {
      return { bound: false, reason: "expected revision does not advance to state revision" };
    }
    const receipts = stateDoc.receipts;
    const entry = receipts && typeof receipts === "object" && !Array.isArray(receipts)
      ? Object.values(receipts).find((row: any) => row?.receipt?.revision === revision
        && typeof row.receipt.operation_id === "string"
        && (shown.length
          ? shown.some((seen) => seen.operation_id === row.receipt.operation_id)
          : opIdMatches(parsed!.op_id, row.receipt.operation_id))) as any : null;
    const receipt = entry && typeof entry === "object" ? entry.receipt : null;
    if (!receipt || typeof receipt !== "object"
        || !(shown.length ? takesRun(receipt) : receipt.operation === "transition")
        || receipt.status !== "ok"
        || receipt.run_id !== runId || receipt.revision !== revision) {
      return { bound: false, reason: "no matching successful receipt" };
    }
  }
  const now = nowDate(input.now);
  const stamp = stampOf(now);
  const existing = readBindings(root);
  const doc = existing || { schema: BINDING_SCHEMA, bindings: {} };
  const bindings: Record<string, any> = {};
  for (const [sid, value] of Object.entries(doc.bindings)) {
    if (sid === input.sessionId || !value || typeof value !== "object") continue;
    const valueRoot = realpathOrNull(String((value as any).project_root || ""));
    const same = (value as any).run_id === runId && (value as any).branch === branch
      && valueRoot === root;
    if (!same) bindings[sid] = value;
  }
  bindings[input.sessionId] = {
    session_id: input.sessionId,
    run_id: runId,
    revision,
    project_root: root,
    branch,
    updated: stamp,
  };
  const keep = [input.sessionId, ...Object.keys(bindings).filter((sid) => sid !== input.sessionId)
    .sort((a, b) => String(bindings[b]?.updated || "").localeCompare(String(bindings[a]?.updated || "")))
    .slice(0, MAX_BINDINGS - 1)];
  const out = {
    schema: BINDING_SCHEMA,
    bindings: Object.fromEntries(keep.map((sid) => [sid, bindings[sid]])),
  };
  if (!writeBindings(root, out)) return { bound: false, reason: "bindings write refused" };
  return { bound: true, root, run_id: runId, revision, branch };
}

export function bindingOk(root: string, state: any, sessionId: string, now?: Date): boolean {
  const doc = readBindings(root);
  if (!doc) return false;
  const owner = state && state.owner && typeof state.owner === "object" ? state.owner : {};
  const stateBranch = owner.branch || state?.branch;
  const stateRoot = owner.root || state?.root || root;
  const rootReal = realpathOrNull(root);
  const ownerReal = realpathOrNull(String(stateRoot || ""));
  if (!rootReal || !ownerReal || rootReal !== ownerReal) return false;
  const current = nowDate(now);
  const valid: string[] = [];
  for (const [sid, entry] of Object.entries(doc.bindings)) {
    if (!entry || typeof entry !== "object") continue;
    if ((entry as any).session_id !== sid) continue;
    if ((entry as any).run_id !== state?.run_id || (entry as any).branch !== stateBranch) continue;
    const entryRoot = realpathOrNull(String((entry as any).project_root || ""));
    if (entryRoot !== rootReal) continue;
    const ts = Date.parse(String((entry as any).updated || ""));
    if (!Number.isFinite(ts)) continue;
    const age = (current.getTime() - ts) / 1000;
    if (age < -STORE_FUTURE_S || age > MAX_BINDING_AGE_S) continue;
    valid.push(sid);
  }
  return valid.length === 1 && valid[0] === sessionId;
}
