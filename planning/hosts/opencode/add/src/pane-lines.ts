// The plan panel as rows of coloured spans, for the session panel in tui.tsx.
//
// The rows of every plan in flight come first, as the bar draws them. Below them is one
// plan, the one being executed or else the first with tasks: its master's register, then each stage
// with its gate count and each task with its mark. Everything is read from the document
// plan-progress.py --json prints; no plan file is parsed here. Like progress-lines.ts it
// needs no screen, so Node's test runner covers it.
import { progressRows, type Span } from "./progress-lines.ts";

export const NO_PLAN = "No plan in flight";
export const UNREAD = "The plan could not be read yet";

const MARK: Record<string, string> = { done: "✔", partial: "◐", open: "○" };
const markOf = (status: unknown): string => MARK[String(status)] ?? "·";
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const list = (v: unknown): any[] => (Array.isArray(v) ? v.filter((x) => x !== null && typeof x === "object") : []);

/** True where this OpenCode can open a session panel; earlier 2.x builds cannot. */
export function panelSupported(context: any): boolean {
  return typeof context?.ui?.panel?.open === "function";
}

// One row per entry of a master's register: finished, in flight, not started or missing.
function registerRows(subplans: any[]): Span[][] {
  const done = subplans.filter((s) => s.status === "done").length;
  return [
    [{ text: " " }],
    [{ text: `Sub-plans ${done}/${subplans.length} done` }],
    ...subplans.map((s): Span[] => {
      const count = typeof s.total === "number" ? `${Number(s.done) || 0}/${s.total}` : "plan not found";
      return [{ text: `  ${markOf(s.status)} ${s.number ?? "?"} ${str(s.title) || str(s.name)}  ${count}`, dim: s.status === "done" }];
    }),
  ];
}

// Each stage's heading and tasks; `current` is the task the run is on, or null.
function stageRows(stages: any[], current: string | null, colour: string | undefined): Span[][] {
  const out: Span[][] = [];
  for (const stage of stages) {
    const name = str(stage.name) ? ` — ${stage.name}` : "";
    const head = typeof stage.number === "number" ? `Stage ${stage.number}` : "Tasks";
    // The count comes before the name: a long name is cut at the panel's edge.
    const gate = Number(stage.gate_total) > 0 ? ` · gate ${Number(stage.gate_checked) || 0}/${stage.gate_total}` : "";
    out.push([{ text: " " }], [{ text: head + gate + (typeof stage.number === "number" ? name : "") }]);
    for (const t of list(stage.tasks)) {
      const on = current !== null && t.id === current;
      const text = `${on ? "▶" : " "} ${markOf(t.status)} ${str(t.id)} ${str(t.title)}`;
      out.push([{ text, ...(on && colour ? { color: colour } : {}), dim: !on && t.status === "done" }]);
    }
  }
  return out;
}

/** The panel's rows for `doc`, each cut to `width` cells when one is given. */
export function paneRows(doc: any, width?: number): Span[][] {
  // progressRows makes each text plain, keeps only #rrggbb colours and cuts a long row, so
  // the rows built here go through it too, in the shape the renderer sends its own.
  const fit = (rows: Span[][]): Span[][] => progressRows({ groups: rows.map((r) => ({ line_spans: r })) }, width);
  if (!Array.isArray(doc?.groups)) return fit([[{ text: UNREAD, dim: true }]]);
  const groups = list(doc.groups);
  if (groups.length === 0) return fit([[{ text: NO_PLAN, dim: true }]]);

  // A master has no tasks of its own, so between runs the first sub-plan in flight is shown.
  const shown = groups.find((g) => g.role === "pinned")
    ?? groups.find((g) => list(doc.details?.[g.id]?.stages).length > 0) ?? groups[0];
  // A sub-plan's master is the nearest top-level row above it.
  const owner = groups.slice(0, groups.indexOf(shown) + 1).reverse().find((g) => !g.depth) ?? shown;
  const detail = doc.details?.[shown.id];
  const subplans = list(doc.details?.[owner.id]?.subplans);
  const current = shown.role === "pinned" && shown.phase === "task" && str(shown.task) ? shown.task : null;

  const rows: Span[][] = [];
  if (subplans.length > 0) rows.push(...registerRows(subplans));
  if (detail) rows.push(...stageRows(list(detail.stages), current, doc.palette?.cyan));
  else rows.push([{ text: " " }], [{ text: "Its stages and tasks could not be read", dim: true }]);
  return [...progressRows({ groups }, width), ...fit(rows)];
}
