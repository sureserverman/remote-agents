/**
 * pi-staged-planning — the package's one Pi extension entry.
 *
 * The extension factory registers one diagnostic command and, later stages add, the
 * dispatch, usage and lifecycle adapters through the same Pi extension API. Helpers
 * are resolved relative to this installed module (packageRoot()), never against the
 * project working directory. The factory fails visibly when the Pi extension API is
 * incompatible instead of loading a partial toolset.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const REQUIRED_API = ["on", "registerCommand", "registerTool", "getAllTools"] as const;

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
  pi.registerCommand("planning-diagnose", {
    description: "Show staged-planning package path, extension API and helper reachability",
    handler: async (_args, ctx) => {
      const required = [
        "skills",
        "agents",
        "hooks/plan_continue_classify.py",
        "references/handoff-protocol.md",
        "skills/executing-plans/scripts/plan-state.py",
      ];
      const missing = required.filter((rel) => !existsSync(join(root, rel)));
      const lines = [
        `package: ${root}`,
        `version: ${version}`,
        `api: ${REQUIRED_API.join(",")}`,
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
