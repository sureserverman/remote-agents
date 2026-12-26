/**
 * Pi compaction recovery: `session_compact` arms a marker, and the next `context`
 * request includes the run card from core `run-card.py` exactly once.
 *
 * Only the bound active top-level session sees a card; held/waiting/handoff runs,
 * foreign or ambiguous bindings, stale branch projections, aborts, reloads, branch
 * changes, compaction failures and session shutdown clear or suppress the marker.
 * Fails open: any failure adds nothing and never throws.
 */
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";
import {
  MAX_STATE_BYTES,
  bindingOk,
  gitInfo,
  readClaudeJson,
  runState,
} from "./telemetry.ts";

export const RUN_CARD_TYPE = "run-card";
export const RUN_CARD_FIRST_LINES = [
  "PLAN RUN IN FLIGHT",
  "PLAN RUN FINISHED, ITS MASTER PLAN IS NOT",
];
export const RUN_CARD_MAX_CHARS = 2400;
export const RUN_CARD_TIMEOUT_MS = 4000;

export type RecoveryOptions = {
  packageRoot: string;
  python?: string;
  timeoutMs?: number;
  env?: Record<string, string | undefined>;
  now?: Date | (() => Date);
};

type Marker = {
  sessionId: string;
  compactionId: string;
  reason: string | null;
  armedAt: number;
};

export class RecoveryController {
  packageRoot: string;
  python: string;
  timeoutMs: number;
  env: Record<string, string | undefined>;
  now: () => Date;
  markers: Map<string, Marker>;

  constructor(options: RecoveryOptions) {
    this.packageRoot = options.packageRoot;
    this.python = options.python || options.env?.PYTHON || process.env.PYTHON || "python3";
    const rawTimeout = options.timeoutMs
      ?? Number((options.env ?? process.env).PI_RUN_CARD_TIMEOUT ?? "") * 1000;
    this.timeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0
      ? Math.max(50, Math.floor(rawTimeout)) : RUN_CARD_TIMEOUT_MS;
    this.env = options.env ?? process.env;
    const now = options.now;
    this.now = typeof now === "function" ? now : () => (now instanceof Date ? now : new Date());
    this.markers = new Map();
  }

  sessionOf(ctx: any): string {
    try {
      const id = ctx?.sessionManager?.getSessionId?.();
      return typeof id === "string" ? id : "";
    } catch {
      return "";
    }
  }

  onCompact(event: any, ctx: any): boolean {
    try {
      const sessionId = this.sessionOf(ctx);
      const compactionId = event?.compactionEntry?.id;
      if (!sessionId || typeof compactionId !== "string" || !compactionId) return false;
      this.markers.set(sessionId, {
        sessionId,
        compactionId,
        reason: typeof event?.reason === "string" ? event.reason : null,
        armedAt: this.now().getTime(),
      });
      return true;
    } catch {
      return false;
    }
  }

  onCompactFailed(_event: any, ctx: any): void {
    const sid = this.sessionOf(ctx);
    if (sid) this.markers.delete(sid);
    else this.markers.clear();
  }

  onSessionStart(event: any, ctx: any): void {
    try {
      const sid = this.sessionOf(ctx);
      if (sid) this.markers.delete(sid);
      // A reload/new/resume/fork starts a fresh extension lifetime; drop any leftover
      // marker so a stale compaction cannot inject after the restart.
      if (event?.reason === "reload" || event?.reason === "new"
          || event?.reason === "resume" || event?.reason === "fork") {
        this.markers.clear();
      }
    } catch {
      this.markers.clear();
    }
  }

  onSessionShutdown(_event: any, ctx: any): void {
    const sid = this.sessionOf(ctx);
    if (sid) this.markers.delete(sid);
    else this.markers.clear();
  }

  onBranchChange(_event: any, ctx: any): void {
    const sid = this.sessionOf(ctx);
    if (sid) this.markers.delete(sid);
    else this.markers.clear();
  }

  checkProjection(ctx: any, sessionId: string): boolean {
    const marker = this.markers.get(sessionId);
    if (!marker) return false;
    try {
      const branch = typeof ctx?.sessionManager?.getBranch === "function"
        ? ctx.sessionManager.getBranch() : [];
      if (!Array.isArray(branch)) {
        this.markers.delete(sessionId);
        return false;
      }
      const onBranch = branch.some((entry: any) =>
        entry && entry.type === "compaction" && entry.id === marker.compactionId);
      if (!onBranch) {
        this.markers.delete(sessionId);
        return false;
      }
      if (typeof ctx?.sessionManager?.buildSessionProjection === "function") {
        const projection = ctx.sessionManager.buildSessionProjection();
        const entries = Array.isArray(projection?.entries) ? projection.entries : null;
        if (entries) {
          const inProjection = entries.some((entry: any) =>
            entry?.sourceEntry?.id === marker.compactionId);
          if (!inProjection) {
            this.markers.delete(sessionId);
            return false;
          }
        }
      }
      return true;
    } catch {
      this.markers.delete(sessionId);
      return false;
    }
  }

  beforeTool(_event: any, ctx: any): void {
    try {
      const sid = this.sessionOf(ctx);
      if (sid && this.markers.has(sid)) this.checkProjection(ctx, sid);
    } catch {
      /* fail open */
    }
  }

  _card(root: string, sessionFile: string | null): string {
    const script = join(this.packageRoot, "skills", "executing-plans", "scripts", "run-card.py");
    if (!existsSync(script)) return "";
    const args = ["-B", script, "--root", root];
    if (sessionFile && existsSync(sessionFile)) {
      args.push("--session-transcript", sessionFile);
    }
    const result = spawnSync(this.python, args, {
      cwd: root,
      env: { ...process.env, ...this.env, PYTHONDONTWRITEBYTECODE: "1" },
      encoding: "utf8",
      timeout: this.timeoutMs,
      maxBuffer: 512 * 1024,
      windowsHide: true,
    });
    if (result.error || result.status !== 0) return "";
    const text = String(result.stdout || "").trim();
    if (!text || text.length > RUN_CARD_MAX_CHARS * 4) return "";
    return text;
  }

  onContext(event: any, ctx: any): { messages: any[] } | undefined {
    try {
      const sessionId = this.sessionOf(ctx);
      if (!sessionId || !this.markers.has(sessionId)) return undefined;
      if (!this.checkProjection(ctx, sessionId)) return undefined;
      const cwd = ctx?.cwd;
      if (typeof cwd !== "string" || !cwd) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const git = gitInfo(cwd);
      if (!git) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const root = git.root;
      const state = runState(root);
      if (!state) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const rawState = readClaudeJson(root, "plan-progress.json", MAX_STATE_BYTES);
      if (!rawState || typeof rawState !== "object" || Array.isArray(rawState)) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const disposition = typeof rawState.disposition === "string" ? rawState.disposition : "";
      if (disposition === "awaiting_owner_decision" || disposition === "waiting_external"
          || disposition === "handoff") {
        this.markers.delete(sessionId);
        return undefined;
      }
      if (!bindingOk(root, state, sessionId, this.now())) {
        this.markers.delete(sessionId);
        return undefined;
      }
      let sessionFile: string | null = null;
      try {
        const f = ctx?.sessionManager?.getSessionFile?.();
        if (typeof f === "string" && f) sessionFile = f;
      } catch {
        sessionFile = null;
      }
      const card = this._card(root, sessionFile);
      if (!card) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const lines = card.split(/\r?\n/).filter(Boolean);
      const first = lines[0] || "";
      if (!RUN_CARD_FIRST_LINES.some((prefix) => first.startsWith(prefix))) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const runLine = lines.find((line) => line.startsWith("Run: ")) || "";
      if (state.run_id && !runLine.includes(String(state.run_id).slice(0, 8))) {
        this.markers.delete(sessionId);
        return undefined;
      }
      const rootReal = root;
      if (!card.includes(rootReal)) {
        this.markers.delete(sessionId);
        return undefined;
      }
      this.markers.delete(sessionId);
      const messages = Array.isArray(event?.messages) ? [...event.messages] : [];
      const already = messages.some((m: any) =>
        m && m.role === "custom" && m.customType === RUN_CARD_TYPE && m.content === card);
      if (already) return undefined;
      const message = {
        role: "custom",
        customType: RUN_CARD_TYPE,
        content: card,
        display: false,
        details: { source: RUN_CARD_TYPE },
        timestamp: this.now().getTime(),
      };
      return { messages: [...messages, message] };
    } catch {
      const sid = this.sessionOf(ctx);
      if (sid) this.markers.delete(sid);
      return undefined;
    }
  }
}

export function createRecovery(options: RecoveryOptions): RecoveryController {
  return new RecoveryController(options);
}
