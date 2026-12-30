/**
 * Pi continuation adapter: the `agent_before_settle` boundary decides whether one
 * forced continuation is owed for an owned, bound, active run.
 *
 * It uses the shared classifier (hooks/plan_continue_classify.py) through its
 * `--inputs` contract and CLI, requires PI_PLAN_CONTINUE=1 (opt-in), a positive
 * session-to-run binding, a durable per-run/per-key counter, and fails open on
 * every malformed, stale, aborted, pending, terminal or unwritable input.
 *
 * Deterministic helpers only; index.ts wires the Pi event handler.
 */
import { createHash } from "node:crypto";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { dirname, join } from "node:path";
import {
  bindingOk,
  pathExists,
  readClaudeJson,
  runState,
  writeClaudeJson,
} from "./telemetry.ts";

export const CONTINUE_COUNTER = "plan-continue-count.json";
export const CONTINUE_SCHEMA = "pi-plan-continue-count.v1";
export const CONTINUE_MAX_BYTES = 64 * 1024;
export const DEFAULT_MAX = 3;
export const MIN_PI_VERSION = [1, 11, 0];
export const CUSTOM_TYPE = "plan-continue";

export type ContinueSupport = {
  enabled: boolean;
  diagnostic: string | null;
  version: string | null;
};

export type BeforeSettleInput = {
  packageRoot: string;
  cwd: string;
  sessionId: string;
  lastText: string;
  outcome?: string;
  aborted?: boolean;
  pendingMessages?: number;
  hasPendingMessages?: boolean;
  pendingQuestion?: boolean;
  entries?: any[];
  version?: string | null;
  env?: Record<string, string | undefined>;
  python?: string;
  timeoutMs?: number;
  now?: Date;
};

export type ContinueDecision =
  | { action: "continue"; entry: any; reason: string; count: number }
  | { action: "allow"; reason: string; diagnostic?: string };

function parseVersion(text: string | null | undefined): number[] | null {
  if (typeof text !== "string") return null;
  const match = text.trim().match(/^v?(\d+)\.(\d+)\.(\d+)/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function detectPiVersion(
  argv1: string | undefined = process.argv[1],
  env: Record<string, string | undefined> = process.env,
): string | null {
  if (typeof env.PI_CODING_AGENT_VERSION === "string" && env.PI_CODING_AGENT_VERSION.trim()) {
    return env.PI_CODING_AGENT_VERSION.trim();
  }
  if (typeof argv1 !== "string" || !argv1) return null;
  let path: string | null = null;
  try {
    path = realpathSync(argv1);
  } catch {
    path = argv1;
  }
  let dir = dirname(path);
  for (;;) {
    const manifest = join(dir, "package.json");
    if (existsSync(manifest)) {
      try {
        const doc = JSON.parse(readFileSync(manifest, "utf8"));
        if (typeof doc?.name === "string" && /pi-coding-agent/.test(doc.name)
            && typeof doc?.version === "string") {
          return doc.version;
        }
      } catch {
        /* keep walking */
      }
    }
    const parent = dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

export function continuationSupport(version: string | null | undefined): ContinueSupport {
  const parsed = parseVersion(version ?? null);
  if (!parsed) {
    return {
      enabled: false,
      diagnostic:
        "plan-continue disabled: cannot determine the installed Pi version; needs Pi " +
        `${MIN_PI_VERSION.join(".")} or later with agent_before_settle`,
      version: version ?? null,
    };
  }
  const compatible = parsed[0] > MIN_PI_VERSION[0]
    || (parsed[0] === MIN_PI_VERSION[0] && parsed[1] > MIN_PI_VERSION[1])
    || (parsed[0] === MIN_PI_VERSION[0] && parsed[1] === MIN_PI_VERSION[1]
        && parsed[2] >= MIN_PI_VERSION[2]);
  if (!compatible) {
    return {
      enabled: false,
      diagnostic:
        `plan-continue disabled: Pi ${version} is incompatible; needs Pi ` +
        `${MIN_PI_VERSION.join(".")} or later with agent_before_settle`,
      version: version ?? null,
    };
  }
  return { enabled: true, diagnostic: null, version: version ?? null };
}

export function sanitizeReason(text: unknown, limitBytes = 2048): string {
  let value = typeof text === "string" ? text : "";
  if (!value.trim()) return "Continue the authorized plan work in this run.";
  value = value.replace(/\r\n?/g, "\n");
  value = value.replace(/[\u0000-\u0008\u000B-\u001F\u007F-\u009F]/g, "");
  value = value.replace(/[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g, "");
  if (typeof (value as any).toWellFormed === "function") value = (value as any).toWellFormed();
  else value = value.replace(/[\uD800-\uDFFF]/g, "");
  value = value.replace(/[ \t]+/g, " ").replace(/\n{3,}/g, "\n\n").trim();
  let data = Buffer.from(value, "utf8");
  if (data.length > limitBytes) {
    const cut = data.subarray(0, Math.max(0, limitBytes - 16)).toString("utf8");
    value = cut + "\n...(truncated)";
    data = Buffer.from(value, "utf8");
  }
  return value.length ? value : "Continue the authorized plan work in this run.";
}

function assistantTextFromMessage(message: any): string {
  const content = message?.content;
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((part: any) => (part && typeof part.text === "string" ? part.text : ""))
    .filter(Boolean)
    .join("\n");
}

export function lastAssistantText(ctx: any, event?: any): string {
  try {
    const branch = typeof ctx?.sessionManager?.getBranch === "function"
      ? ctx.sessionManager.getBranch() : [];
    for (let i = branch.length - 1; i >= 0; i--) {
      const entry = branch[i];
      if (entry && entry.type === "message" && entry.message && entry.message.role === "assistant") {
        const text = assistantTextFromMessage(entry.message);
        if (text.trim()) return text;
      }
    }
  } catch {
    /* fall through */
  }
  try {
    const messages = event?.context?.contextMessages;
    if (Array.isArray(messages)) {
      for (let i = messages.length - 1; i >= 0; i--) {
        const msg = messages[i];
        if (msg && msg.role === "assistant") {
          const text = assistantTextFromMessage(msg);
          if (text.trim()) return text;
        }
      }
    }
  } catch {
    /* ignore */
  }
  return "";
}

function pythonBin(input: BeforeSettleInput): string {
  const env = input.env ?? process.env;
  return input.python || env.PYTHON || "python3";
}

function timeoutMs(input: BeforeSettleInput): number {
  if (typeof input.timeoutMs === "number" && Number.isFinite(input.timeoutMs) && input.timeoutMs > 0) {
    return Math.max(1, Math.floor(input.timeoutMs));
  }
  const env = input.env ?? process.env;
  const raw = Number(env.PI_PLAN_CONTINUE_HOOK_TIMEOUT ?? "4");
  return Number.isFinite(raw) && raw > 0 ? Math.max(1, Math.floor(raw * 1000)) : 4000;
}

function runClassifier(
  input: BeforeSettleInput,
  script: string,
  args: string[],
  payload: unknown,
): any {
  const result = spawnSync(pythonBin(input), ["-I", "-B", script, ...args], {
    input: JSON.stringify(payload),
    encoding: "utf8",
    timeout: timeoutMs(input),
    maxBuffer: 2 * 1024 * 1024,
    windowsHide: true,
  });
  if (result.error || result.status !== 0) return null;
  try {
    const out = JSON.parse(String(result.stdout || "").trim());
    return out && typeof out === "object" ? out : null;
  } catch {
    return null;
  }
}

/** Build the boundary proposal for a continue decision, preserving earlier proposals. */
export function mergeBoundaryResult(
  event: any,
  decision: ContinueDecision,
): { entries: any[]; continue: boolean } | undefined {
  if (decision.action !== "continue" || !decision.entry) return undefined;
  const existing = Array.isArray(event?.entries) ? event.entries : [];
  const already = existing.some((entry: any) =>
    entry && entry.type === "custom_message" && entry.customType === decision.entry.customType);
  const entries = already ? existing : [...existing, decision.entry];
  return { entries, continue: true };
}

export function evaluateBeforeSettle(input: BeforeSettleInput): ContinueDecision {
  try {
    const env = input.env ?? process.env;
    const support = continuationSupport(input.version);
    if (!support.enabled) {
      return {
        action: "allow",
        reason: support.diagnostic || "incompatible host",
        diagnostic: support.diagnostic || "plan-continue disabled: incompatible host",
      };
    }
    if (env.PI_PLAN_CONTINUE !== "1") return { action: "allow", reason: "continuation opt-in is off" };
    if (input.aborted || (input.outcome && input.outcome !== "completed")) {
      return { action: "allow", reason: "aborted or non-completed outcome" };
    }
    if ((input.pendingMessages ?? 0) > 0 || input.hasPendingMessages) {
      return { action: "allow", reason: "pending messages or approval" };
    }
    if (input.pendingQuestion) return { action: "allow", reason: "pending owner question" };
    const cwd = input.cwd;
    if (typeof cwd !== "string" || !cwd || !existsSync(cwd)) {
      return { action: "allow", reason: "invalid cwd" };
    }
    const script = join(input.packageRoot, "hooks", "plan_continue_classify.py");
    if (!existsSync(script)) return { action: "allow", reason: "classifier script missing" };
    const inputs = runClassifier(input, script, ["--inputs"], {
      cwd,
      max: env.PI_PLAN_CONTINUE_MAX ?? "",
    });
    if (!inputs || typeof inputs !== "object") return { action: "allow", reason: "inputs unavailable" };
    const root = inputs.root;
    const state = inputs.state;
    const key = inputs.key;
    const max = Number.isInteger(inputs.max) ? Number(inputs.max) : DEFAULT_MAX;
    if (typeof root !== "string" || !root || !state || typeof state !== "object"
        || Array.isArray(state) || typeof key !== "string" || !key) {
      return { action: "allow", reason: "no valid owned active run" };
    }
    if (state.state_status === "state_error") {
      return { action: "allow", reason: "state_error" };
    }
    const disposition = typeof state.disposition === "string" ? state.disposition : "";
    if (disposition === "awaiting_owner_decision" || disposition === "handoff"
        || disposition === "waiting_external") {
      return { action: "allow", reason: `deliberate stop: ${disposition}` };
    }
    const now = input.now instanceof Date ? input.now : new Date();
    const verified = runState(root);
    if (!verified || verified.run_id !== state.run_id || verified.revision !== state.revision
        || verified.branch !== state.owner?.branch) {
      return { action: "allow", reason: "run state is not verifiably owned" };
    }
    if (!bindingOk(root, state, input.sessionId, now)) {
      return { action: "allow", reason: "no positive session-to-run binding" };
    }
    const lastText = typeof input.lastText === "string" ? input.lastText : "";
    if (!lastText.trim()) return { action: "allow", reason: "no assistant text" };
    if (lastText.includes("ACTION NEEDED")) {
      return { action: "allow", reason: "ACTION NEEDED stop" };
    }
    const counterPath = join(root, ".claude", CONTINUE_COUNTER);
    const counterRaw = readClaudeJson(root, CONTINUE_COUNTER, CONTINUE_MAX_BYTES);
    let counter: any;
    if (counterRaw === null) {
      if (pathExists(counterPath)) return { action: "allow", reason: "malformed or unsafe counter" };
      counter = { schema: CONTINUE_SCHEMA, run_id: state.run_id, counts: {} };
    } else {
      if (typeof counterRaw !== "object" || Array.isArray(counterRaw)
          || counterRaw.schema !== CONTINUE_SCHEMA
          || !counterRaw.counts || typeof counterRaw.counts !== "object"
          || Array.isArray(counterRaw.counts)) {
        return { action: "allow", reason: "malformed counter" };
      }
      counter = counterRaw;
      if (counter.run_id !== state.run_id) counter = { schema: CONTINUE_SCHEMA, run_id: state.run_id, counts: {} };
    }
    let entry = counter.counts[key];
    if (entry === undefined) entry = { count: 0, last_event: null };
    if (!entry || typeof entry !== "object" || !Number.isInteger(entry.count) || entry.count < 0) {
      return { action: "allow", reason: "malformed counter entry" };
    }
    let signatureFields: string;
    try {
      signatureFields = JSON.stringify({
        sessionId: input.sessionId,
        runId: state.run_id,
        revision: state.revision,
        key,
        outcome: input.outcome ?? null,
        lastText,
        entries: Array.isArray(input.entries) ? input.entries : [],
      });
    } catch {
      return { action: "allow", reason: "unserializable event" };
    }
    const signature = createHash("sha256").update(signatureFields).digest("hex");
    if (entry.last_event === signature) {
      return { action: "allow", reason: "replayed boundary already counted" };
    }
    const count = entry.count;
    const contextUsage = join(
      input.packageRoot, "skills", "executing-plans", "scripts", "context-usage.py");
    const classified = runClassifier(input, script, [], {
      state,
      last_text: lastText,
      count,
      max,
      context_usage_path: contextUsage,
      check_updated: true,
    });
    if (!classified || typeof classified !== "object" || classified.decision !== "block") {
      return { action: "allow", reason: "classifier allowed the stop" };
    }
    const nextCounter = {
      schema: CONTINUE_SCHEMA,
      run_id: state.run_id,
      counts: {
        ...counter.counts,
        [key]: { count: count + 1, last_event: signature },
      },
    };
    if (!writeClaudeJson(root, CONTINUE_COUNTER, nextCounter, CONTINUE_MAX_BYTES)) {
      return { action: "allow", reason: "counter write failed" };
    }
    const reason = sanitizeReason(classified.reason);
    const entryDraft = {
      type: "custom_message",
      customType: CUSTOM_TYPE,
      content: reason,
      display: false,
    };
    return { action: "continue", entry: entryDraft, reason, count: count + 1 };
  } catch {
    return { action: "allow", reason: "continuation adapter failed open" };
  }
}
