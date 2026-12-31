/**
 * run-card — after a compaction, tells the session that drives a plan run where the run is.
 *
 * A compaction drops the script calls and the skill section a run was working from.
 * run-card.py prints them back in one short text. OpenCode calls the session hook
 * `experimental.step` before each request to the model, once more when a compaction has just
 * been applied, and stores the messages it adds; so the card added there is read before the
 * next answer. The hook looks for a new compaction at every step. The compaction events come
 * too late for this: near the limit OpenCode prepares the summary in the background, applies
 * it at once, and its events reach a plugin after the step (seen on 2.6.4). A session left
 * idle after a compaction gets the card with its next turn; the card never starts one.
 *
 * Only the session driving the run gets it (the driver record of plan-continue.ts): the
 * card's calls change the run, and a side chat in the same repo must not hold them. The run
 * is the one that session last wrote, which may be in another worktree. run-card.py is told
 * to print that run or nothing: asked by a person it would show another worktree's instead.
 *
 * It FAILS OPEN: no run, an empty card, a script that fails or runs over its time, or any
 * error of its own sends nothing, and nothing is thrown.
 *
 * Erasable TypeScript only, as index.ts.
 */
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { drivenRun, type ContinueOptions } from "./plan-continue.ts";

const CARD = fileURLToPath(new URL("../skills/executing-plans/scripts/run-card.py", import.meta.url));

/** The card for the run at `root`, or "". */
function card(root: string, timeoutMs: number): Promise<string> {
  return new Promise((done) => {
    let out = "";
    let child: ReturnType<typeof spawn>;
    try {
      child = spawn("python3", [CARD, "--root", root, "--session-transcript="], { stdio: ["ignore", "pipe", "ignore"] });
    } catch {
      return done("");
    }
    const timer = setTimeout(() => {
      out = "";
      try { child.kill("SIGKILL"); } catch { /* already gone */ }
      done("");
    }, timeoutMs);
    child.stdout?.on("data", (b: Buffer) => { out += b.toString("utf8"); });
    child.on("error", () => { clearTimeout(timer); done(""); });
    child.on("close", (code: number | null) => { clearTimeout(timer); done(code === 0 ? out.trim() : ""); });
  });
}

export function createRunCard(opts: ContinueOptions = {}) {
  return async (ctx: any): Promise<void> => {
    await ctx.session.hook("experimental.step", async (event: any): Promise<void> => {
      try {
        const sessionID = event?.sessionID;
        const messages = await ctx.session.context({ sessionID });
        if (!Array.isArray(messages)) return;
        const at = messages.findLastIndex((m: any) => m?.type === "compaction");
        // An answer or the card after it: this compaction has been dealt with.
        if (messages[at]?.status !== "completed"
            || messages.slice(at).some((m: any) => m?.type === "assistant" || isCard(m))) return;
        const root = (await drivenRun(ctx, await ctx.session.get({ sessionID }), sessionID, opts))?.root;
        const text = root ? await card(root, opts.timeoutMs ?? 30000) : "";
        if (text) event.messages.push({ text, description: "Run card", metadata: { source: "run-card" } });
      } catch {
        // no card: the session goes on from its summary
      }
    });
  };
}

const isCard = (m: any): boolean => m?.type === "synthetic" && m.metadata?.source === "run-card";
