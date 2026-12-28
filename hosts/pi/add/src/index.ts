/**
 * pi-staged-planning — the package's one Pi extension entry.
 *
 * The extension factory registers the ask_owner and planning_dispatch tools and the
 * planning-diagnose command; later stages add the usage and lifecycle adapters through
 * the same Pi extension API. Helpers are resolved relative to this installed module
 * (packageRoot()), never against the project working directory. The factory fails
 * visibly when the Pi extension API is incompatible instead of loading a partial
 * toolset.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { randomUUID } from "node:crypto";
import {
  DispatchError,
  formatResults,
  runDispatchRequests,
  type DispatchRequest,
} from "./dispatch.ts";
import {
  bindFromToolResult,
  captureSample,
  clearPendingQuestion,
  invalidateSession,
  observeCompaction,
  PENDING_QUESTION_MAX_BYTES,
  pendingQuestionForSession,
  switchSession,
} from "./telemetry.ts";
import {
  continuationSupport,
  detectPiVersion,
  evaluateBeforeSettle,
  lastAssistantText,
  mergeBoundaryResult,
} from "./continue.ts";
import { createRecovery } from "./recovery.ts";
import {
  createViewRuntime,
  installViewCommands,
  type CommandInstall,
} from "./view.ts";

const REQUIRED_API = ["on", "registerCommand", "registerTool", "getAllTools"] as const;

const ASK_OWNER_PARAMS = Type.Object({
  question: Type.String({ description: "The question for the owner." }),
  options: Type.Optional(Type.Array(Type.String({ description: "One answer choice." }), {
    description: "Optional fixed choices; omit for free-form input.",
  })),
});

function serializePendingQuestion(question: string, options: string[], sessionId: string): string {
  const askedAt = new Date().toISOString();
  const make = (q: string, opts: string[]) => `${JSON.stringify({
    question: q,
    options: opts,
    asked_at: askedAt,
    status: "pending",
    ...(sessionId ? { session_id: sessionId } : {}),
  }, null, 2)}\n`;
  const fits = (text: string) => Buffer.byteLength(text, "utf8") <= PENDING_QUESTION_MAX_BYTES;
  let opts = options.slice(0, 32).map((o) => (o.length > 256 ? `${o.slice(0, 255)}…` : o));
  let q = question;
  while (opts.length > 0 && !fits(make(q, opts))) opts = opts.slice(0, -1);
  if (!fits(make(q, opts))) {
    const chars = Array.from(q);
    let low = 0;
    let high = chars.length;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      const candidate = `${chars.slice(0, mid).join("")}… [truncated]`;
      if (fits(make(candidate, opts))) low = mid;
      else high = mid - 1;
    }
    q = low > 0 ? `${chars.slice(0, low).join("")}… [truncated]` : "[question omitted: too large]";
  }
  let text = make(q, opts);
  if (!fits(text)) {
    opts = [];
    q = "[question omitted: too large]";
    text = make(q, opts);
  }
  return text;
}

const DISPATCH_REQUEST = Type.Object({
  role: Type.String({
    description:
      "Named role brief: architecture-researcher, code-reviewer, design-handoff-reproducer, goal-evaluator or general-worker.",
  }),
  task: Type.String({ description: "The task for the fresh child worker." }),
  scopes: Type.Optional(Type.Array(Type.String(), {
    description: "Disjoint file or directory scopes: required for parallel write-capable roles.",
  })),
  files: Type.Optional(Type.Array(Type.String(), {
    description: "Relevant file paths the worker may read or change.",
  })),
  diff: Type.Optional(Type.String({
    description: "Parent-prepared read-only diff or history for a reviewer; never the parent transcript.",
  })),
  stage_goal: Type.Optional(Type.String({ description: "The stage goal, verbatim." })),
  decisions: Type.Optional(Type.String({ description: "Decisions in force for this task." })),
  stack_skill: Type.Optional(Type.String({ description: "The name of an installed stack skill; the worker reads its SKILL.md first." })),
  timeout_ms: Type.Optional(Type.Integer({ minimum: 1, description: "Optional per-worker timeout in milliseconds." })),
});

const DISPATCH_PARAMS = Type.Object({
  requests: Type.Array(DISPATCH_REQUEST, {
    minItems: 1,
    description: "One or more named role briefs to run in a bounded pool (default two).",
  }),
  concurrency: Type.Optional(Type.Integer({
    minimum: 1,
    maximum: 8,
    description: "Maximum concurrent children (default two).",
  })),
  timeout_ms: Type.Optional(Type.Integer({
    minimum: 1,
    description: "Default per-worker timeout in milliseconds (1800000, 30 minutes, when omitted).",
  })),
});

export function packageRoot(): string {
  return dirname(dirname(fileURLToPath(import.meta.url)));
}

function packageVersion(root: string): string {
  try {
    const doc = JSON.parse(readFileSync(join(root, "package.json"), "utf-8"));
    return typeof doc?.version === "string" ? doc.version : "unknown";
  } catch {
    return "unknown";
  }
}

function requireApi(pi: ExtensionAPI): void {
  const missing = REQUIRED_API.filter((name) => {
    return typeof (pi as unknown as Record<string, unknown>)[name] !== "function";
  });
  if (missing.length > 0) {
    throw new Error(
      `pi-staged-planning: incompatible Pi extension API; missing ${missing.join(", ")}`,
    );
  }
}

export default function (pi: ExtensionAPI): void {
  requireApi(pi);
  const root = packageRoot();
  const version = packageVersion(root);

  const sessionIdOf = (ctx: any): string =>
    typeof ctx?.sessionManager?.getSessionId === "function" ? String(ctx.sessionManager.getSessionId() || "") : "";
  const modelInfoOf = (ctx: any) => {
    const model = ctx?.model;
    return {
      provider: typeof model?.provider === "string" ? model.provider : null,
      modelId: typeof model?.id === "string" ? model.id : null,
      modelContextWindow: typeof model?.contextWindow === "number" ? model.contextWindow : null,
    };
  };
  const settingsOf = (): any => {
    try {
      return typeof pi.getSettings === "function" ? pi.getSettings() : null;
    } catch {
      return null;
    }
  };
  const recovery = createRecovery({ packageRoot: root });
  const view = createViewRuntime({ packageRoot: root });
  let viewCommandInfo: CommandInstall | null = null;
  let viewCommandError: string | null = null;

  pi.on("session_start", async (event: any, ctx: any) => {
    try {
      if (!viewCommandInfo && !viewCommandError) {
        viewCommandInfo = installViewCommands(pi, {
          root,
          view,
          warn: (message: string) => {
            try {
              process.stderr.write(`${message}\n`);
            } catch {
              /* stderr unavailable */
            }
          },
        });
      }
    } catch (error) {
      viewCommandError = error instanceof Error ? error.message : String(error);
      try {
        process.stderr.write(`staged-planning: view command registration failed: ${viewCommandError}\n`);
      } catch {
        /* stderr unavailable */
      }
    }
    try {
      await view.start(ctx);
    } catch {
      /* view never breaks the host */
    }
    try {
      recovery.onSessionStart(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
    try {
      const sid = sessionIdOf(ctx);
      if (sid && typeof ctx?.cwd === "string" && ctx.cwd) {
        switchSession({ cwd: ctx.cwd, sessionId: sid, reason: event?.reason || "session_start" });
        if (event?.reason !== "reload") clearPendingQuestion(ctx.cwd, sid);
      }
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("before_agent_start", async (event: any, ctx: any) => {
    try {
      if (event?.messageType !== "user") return;
      const sid = sessionIdOf(ctx);
      const cwd = typeof ctx?.cwd === "string" && ctx.cwd ? ctx.cwd : "";
      if (sid && cwd) clearPendingQuestion(cwd, sid);
    } catch {
      /* pending-question lifecycle never breaks the host */
    }
  });
  pi.on("session_shutdown", async (event: any, ctx: any) => {
    try {
      view.stop();
    } catch {
      /* view never breaks the host */
    }
    try {
      recovery.onSessionShutdown(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
    try {
      const sid = sessionIdOf(ctx);
      if (sid && typeof ctx?.cwd === "string" && ctx.cwd) {
        invalidateSession({ cwd: ctx.cwd, sessionId: sid, reason: `session ${event?.reason || "shutdown"}` });
      }
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("model_select", async (_event: any, ctx: any) => {
    try {
      const sid = sessionIdOf(ctx);
      if (sid && typeof ctx?.cwd === "string" && ctx.cwd) {
        invalidateSession({ cwd: ctx.cwd, sessionId: sid, reason: "model switched" });
      }
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("turn_end", async (_event: any, ctx: any) => {
    try {
      const sid = sessionIdOf(ctx);
      if (!sid || typeof ctx?.cwd !== "string" || !ctx.cwd) return;
      let usage: any = null;
      try {
        usage = typeof ctx.getContextUsage === "function" ? ctx.getContextUsage() : null;
      } catch {
        usage = null;
      }
      let branchEntries: any[] = [];
      try {
        branchEntries = typeof ctx?.sessionManager?.getBranch === "function"
          ? ctx.sessionManager.getBranch() : [];
      } catch {
        branchEntries = [];
      }
      captureSample({
        sessionId: sid,
        cwd: ctx.cwd,
        ...modelInfoOf(ctx),
        usage,
        settings: settingsOf(),
        branchEntries,
      });
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("session_compact", async (event: any, ctx: any) => {
    try {
      const sid = sessionIdOf(ctx);
      if (!sid || typeof ctx?.cwd !== "string" || !ctx.cwd) return;
      const tokensBefore = event?.compactionEntry?.tokensBefore;
      if (!Number.isInteger(tokensBefore)) return;
      let usage: any = null;
      try {
        usage = typeof ctx.getContextUsage === "function" ? ctx.getContextUsage() : null;
      } catch {
        usage = null;
      }
      const info = modelInfoOf(ctx);
      const window = usage && Number.isInteger(usage.contextWindow)
        ? usage.contextWindow : info.modelContextWindow;
      observeCompaction({
        cwd: ctx.cwd,
        sessionId: sid,
        ...info,
        window,
        settings: settingsOf(),
        tokensBefore,
        reason: event?.reason || null,
      });
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("tool_result", async (event: any, ctx: any) => {
    try {
      if (typeof event?.toolName === "string"
          && ["bash", "edit", "write"].includes(event.toolName)) {
        view.requestRefresh();
      }
    } catch {
      /* view never breaks the host */
    }
    try {
      const sid = sessionIdOf(ctx);
      if (!sid || typeof ctx?.cwd !== "string" || !ctx.cwd) return;
      if (event?.toolName !== "bash") return;
      const bound = bindFromToolResult({
        cwd: ctx.cwd,
        sessionId: sid,
        toolName: event.toolName,
        input: event.input,
        content: event.content,
        isError: event.isError,
        parentToolCallId: event.parentToolCallId,
      });
      if (bound.bound) clearPendingQuestion(ctx.cwd, sid);
    } catch {
      /* telemetry never breaks the host */
    }
  });
  pi.on("session_compact", async (event: any, ctx: any) => {
    try {
      recovery.onCompact(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("session_compact_failed", async (event: any, ctx: any) => {
    try {
      recovery.onCompactFailed(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("session_tree", async (event: any, ctx: any) => {
    try {
      recovery.onBranchChange(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("session_before_switch", async (event: any, ctx: any) => {
    try {
      recovery.onBranchChange(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("session_before_fork", async (event: any, ctx: any) => {
    try {
      recovery.onBranchChange(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("session_before_tree", async (event: any, ctx: any) => {
    try {
      recovery.onBranchChange(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });
  pi.on("context", async (event: any, ctx: any) => {
    try {
      return recovery.onContext(event, ctx);
    } catch {
      return;
    }
  });
  pi.on("tool_call", async (event: any, ctx: any) => {
    try {
      recovery.beforeTool(event, ctx);
    } catch {
      /* recovery never breaks the host */
    }
  });

  const continuation = continuationSupport(detectPiVersion());
  if (!continuation.enabled) {
    pi.on("session_start", async (_event: any, ctx: any) => {
      try {
        const message = continuation.diagnostic || "plan-continue disabled: incompatible Pi version";
        if (ctx?.hasUI && ctx?.ui && typeof ctx.ui.notify === "function") {
          ctx.ui.notify(message, "warning");
        } else {
          process.stderr.write(`${message}\n`);
        }
      } catch {
        /* diagnostic must never break the host */
      }
    });
  } else {
    pi.on("agent_before_settle", async (event: any, ctx: any) => {
      try {
        const sid = sessionIdOf(ctx);
        const cwd = ctx?.cwd;
        if (!sid || typeof cwd !== "string" || !cwd) return;
        let pendingMessages = 0;
        try {
          const pending = event?.context?.pendingMessages;
          if (Array.isArray(pending)) pendingMessages = pending.length;
        } catch {
          pendingMessages = 0;
        }
        const pendingQuestion = pendingQuestionForSession(cwd, sid);
        const decision = evaluateBeforeSettle({
          packageRoot: root,
          cwd,
          sessionId: sid,
          lastText: lastAssistantText(ctx, event),
          outcome: event?.outcome,
          aborted: Boolean(ctx?.signal?.aborted),
          pendingMessages,
          hasPendingMessages: typeof ctx?.hasPendingMessages === "function"
            ? ctx.hasPendingMessages() : false,
          pendingQuestion,
          entries: Array.isArray(event?.entries) ? event.entries : [],
          version: continuation.version,
          env: process.env,
        });
        return mergeBoundaryResult(event, decision);
      } catch {
        return;
      }
    });
  }

  pi.registerTool({
    name: "ask_owner",
    label: "Ask owner",
    description:
      "Ask the owner a question and wait for the answer. In a non-interactive run it persists the pending question under .claude/pending-question.json and instructs the caller to stop safely; a timeout or cancellation is never consent.",
    parameters: ASK_OWNER_PARAMS,
    async execute(_toolCallId, params: { question?: string; options?: string[] }, _signal, _onUpdate, ctx) {
      const question = typeof params?.question === "string" ? params.question.trim() : "";
      if (!question) {
        return { content: [{ type: "text" as const, text: "No question was supplied; nothing was asked." }],
                 details: { answered: false, error: "empty question" } };
      }
      const options = Array.isArray(params?.options)
        ? params.options.filter((o: unknown): o is string => typeof o === "string" && o.trim().length > 0).map((o) => o.trim())
        : [];
      if (ctx.hasUI) {
        let answer: string | undefined;
        try {
          answer = options.length > 0
            ? await ctx.ui.select(question, options)
            : await ctx.ui.input(question);
        } catch {
          answer = undefined;
        }
        if (typeof answer === "string" && answer.length > 0) {
          return { content: [{ type: "text" as const, text: `Owner answered: ${answer}` }],
                   details: { answered: true, answer, question, options } };
        }
        return {
          content: [{ type: "text" as const,
                      text: "Owner did not answer (cancelled or timed out). This is not consent; stop and wait for the owner." }],
          details: { answered: false, cancelled: true, question, options },
        };
      }
      const cwd = typeof ctx.cwd === "string" && ctx.cwd ? ctx.cwd : process.cwd();
      const dir = join(cwd, ".claude");
      const file = join(dir, "pending-question.json");
      try {
        mkdirSync(dir, { recursive: true });
        const tmp = `${file}.${process.pid}.${randomUUID()}.tmp`;
        const ownerSession = typeof ctx?.sessionManager?.getSessionId === "function"
          ? String(ctx.sessionManager.getSessionId() || "") : "";
        writeFileSync(tmp, serializePendingQuestion(question, options, ownerSession),
          { mode: 0o600, flag: "wx" });
        renameSync(tmp, file);
      } catch (e) {
        const reason = e instanceof Error ? e.message : String(e);
        return { content: [{ type: "text" as const,
                             text: `Could not persist the owner question (${reason}). Stop and do not treat this as consent.` }],
                 details: { answered: false, persisted: false, question, options } };
      }
      return {
        content: [{ type: "text" as const,
                    text: `No interactive UI is available. The pending owner question was saved to ${file}; stop safely and wait for the owner. A timeout or cancellation is never consent.` }],
        details: { answered: false, persisted: true, path: file, question, options },
      };
    },
  });
  pi.registerTool({
    name: "planning_dispatch",
    label: "Planning dispatch",
    description:
      "Dispatch one or more fresh Pi child workers with named role briefs from the installed package. Each child runs in an isolated process with only its role's allowlisted tools, no session history, no project extensions, skills or prompt files, and no recursive dispatch. Use for review, research, reproduction, goal evaluation or a bounded worker slice; the parent alone integrates, ticks, commits and hands off.",
    parameters: DISPATCH_PARAMS,
    async execute(
      _toolCallId,
      params: { requests?: DispatchRequest[]; concurrency?: number; timeout_ms?: number },
      signal: AbortSignal | undefined,
      _onUpdate,
      ctx,
    ) {
      const cwd = typeof ctx?.cwd === "string" && ctx.cwd ? ctx.cwd : process.cwd();
      try {
        const results = await runDispatchRequests(Array.isArray(params?.requests) ? params.requests : [], {
          root,
          cwd,
          signal,
          model: ctx?.model ? { provider: ctx.model.provider, id: ctx.model.id } : undefined,
          skillPath: (name) => pi.getCommands()
            .find((c) => c.source === "skill" && c.name === `skill:${name}`)?.sourceInfo.path,
          concurrency: params?.concurrency,
          timeoutMs: params?.timeout_ms,
        });
        const failed = results.some((result) => result.status !== "completed");
        return {
          content: [{ type: "text" as const, text: formatResults(results) }],
          details: { results, failed },
        };
      } catch (error) {
        const reason = error instanceof DispatchError
          ? error.message
          : error instanceof Error ? error.message : String(error);
        return {
          content: [{ type: "text" as const, text: `Dispatch blocked: ${reason}` }],
          details: { blocked: true, error: reason },
        };
      }
    },
  });
  pi.registerCommand("planning-diagnose", {
    description: "Show staged-planning package path, extension API and helper reachability",
    handler: async (_args, ctx) => {
      const required = [
        "skills",
        "agents",
        "src/dispatch.ts",
        "src/telemetry.ts",
        "src/continue.ts",
        "src/recovery.ts",
        "src/view.ts",
        "scripts/design-intake.py",
        "hooks/plan_continue_classify.py",
        "references/handoff-protocol.md",
        "skills/executing-plans/scripts/plan-state.py",
      ];
      const missing = required.filter((rel) => !existsSync(join(root, rel)));
      const tools = pi.getAllTools().map((t) => t.name).sort();
      const commandList = viewCommandInfo ? Object.values(viewCommandInfo.names).join(",") : "not installed";
      const lines = [
        `package: ${root}`,
        `version: ${version}`,
        `api: ${REQUIRED_API.join(",")}`,
        `tools: ${tools.join(",")}`,
        `commands: planning-diagnose${commandList === "not installed" ? "" : `,${commandList}`}`,
        ...(viewCommandInfo && viewCommandInfo.conflicts.length > 0
          ? [`command conflicts: ${viewCommandInfo.conflicts.join("; ")}`] : []),
        ...(viewCommandError ? [`command error: ${viewCommandError}`] : []),
        `continuation: ${continuation.enabled ? "enabled" : continuation.diagnostic}`,
        missing.length > 0 ? `missing: ${missing.join(", ")}` : "helpers: reachable",
      ];
      const text = lines.join("\n");
      if (ctx.hasUI) {
        ctx.ui.notify(text, missing.length > 0 ? "error" : "info");
      } else {
        process.stdout.write(`${text}\n`);
      }
    },
  });
}
