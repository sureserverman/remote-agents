/**
 * Pi progress view: the in-editor progress widget, plan-view overlay and utility routes.
 *
 * Everything shown comes from the core `plan-progress.py --json` document (the one
 * renderer every host ships): its ordering, `line_spans` text and palette colors, and
 * the stage/task breakdown for details. Pure row/width helpers stay testable under Node;
 * the runtime owns one bounded poll for external edits plus a tool-result refresh, and
 * releases its timers and only its own widget key on reload or shutdown.
 */
import { execFile } from "node:child_process";
import { join } from "node:path";

export const VIEW_WIDGET_KEY = "planning-plan-progress";
export const VIEW_COMMAND = "plan-view";
export const VIEW_POLL_MS = 2000;
export const VIEW_RENDER_TIMEOUT_MS = 5000;
export const VIEW_SKILL_ROUTES: Record<string, string> = {
  backlog: "backlog",
  decisions: "decisions",
  "project-maturity": "project-maturity",
};

export type Span = { text: string; color?: string; dim?: boolean };
export type ViewGroup = Record<string, any>;

const ANSI_RE = /[\u001b\u009b][[\]()#;?]*(?:(?:(?:[a-zA-Z\d]*(?:;[-a-zA-Z\d/#&.:=?%@~_]+)*)?\u0007)|(?:(?:\d{1,4}(?:[;:]\d{0,4})*)?[\dA-PR-TZcf-nq-uy=><~]))/g;
const ANSI_AT = /^\u001b\[[0-9;?]*[ -/]*[@-~]/;
const CONTROL_RE = /[\u0000-\u001f\u007f-\u009f]/g;
const HIDDEN_RE = /[\p{Cf}\p{Cs}]/gu;
const HEX_RE = /^#[0-9a-f]{6}$/i;
const WIDE_RE = /[\u1100-\u115f\u2e80-\u303e\u3041-\u33ff\u3400-\u4dbf\u4e00-\u9fff\ua000-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6\u{20000}-\u{3fffd}]|\p{Emoji_Presentation}/u;
const ZERO_RE = /\p{M}|[\ufe00-\ufe0f]/u;
const MAX_DISPLAY_LINES = 10;
// The button that opens the whole plan ends the bar's first row, a space before it. A bar
// narrower than BUTTON_FROM has none, as on Claude Code: the row keeps the whole width.
const BUTTON = "[ Plan ]";
const BUTTON_FROM = 24;

function plainText(value: unknown): string {
  if (typeof value !== "string") return "";
  return value
    .replace(ANSI_RE, "")
    .replace(CONTROL_RE, "")
    .replace(HIDDEN_RE, "");
}

function cellOf(ch: string): number {
  return ZERO_RE.test(ch) ? 0 : WIDE_RE.test(ch) ? 2 : 1;
}

/** Terminal cell width of a plain or ANSI-styled string. */
export function textWidth(value: string): number {
  let sum = 0;
  for (const ch of Array.from(String(value ?? "").replace(ANSI_RE, ""))) sum += cellOf(ch);
  return sum;
}

function cellsOfPlain(s: string): number {
  let sum = 0;
  for (const ch of Array.from(s)) sum += cellOf(ch);
  return sum;
}

function cutPlain(s: string, width: number): string {
  if (cellsOfPlain(s) <= width) return s;
  if (width <= 0) return "";
  let out = "";
  let used = 0;
  for (const ch of Array.from(s)) {
    const w = cellOf(ch);
    if (used + w > width - 1) break;
    out += ch;
    used += w;
  }
  return out + "…";
}

function cutSpans(spans: Span[], width: number): Span[] {
  if (cellsOfPlain(spans.map((s) => s.text).join("")) <= width) return spans;
  const out: Span[] = [];
  let room = Math.max(0, width);
  for (const span of spans) {
    if (room <= 0) break;
    const w = cellsOfPlain(span.text);
    if (w <= room) {
      out.push(span);
      room -= w;
    } else {
      out.push({ ...span, text: cutPlain(span.text, room) });
      room = 0;
    }
  }
  const last = out[out.length - 1];
  if (last && !last.text.endsWith("…")) {
    const exact = cutPlain(last.text + " ", cellsOfPlain(last.text));
    if (exact) out[out.length - 1] = { ...last, text: exact };
  }
  return out;
}

function truncateAnsi(value: string, width: number): string {
  const s = String(value ?? "");
  if (width <= 0) return "";
  if (textWidth(s) <= width) return s;
  let out = "";
  let used = 0;
  for (let i = 0; i < s.length;) {
    if (s[i] === "\u001b") {
      const m = ANSI_AT.exec(s.slice(i));
      if (m) {
        out += m[0];
        i += m[0].length;
        continue;
      }
    }
    const cp = s.codePointAt(i);
    if (cp === undefined) break;
    const ch = String.fromCodePoint(cp);
    const w = cellOf(ch);
    if (used + w > width - 1) break;
    out += ch;
    used += w;
    i += ch.length;
  }
  const reset = out.includes("\u001b") ? "\u001b[0m" : "";
  return `${out}…${reset}`;
}

/** Parse a renderer JSON string or validate a document object. */
export function parseProgressDoc(input: unknown): any | null {
  let doc: any = input;
  if (typeof input === "string") {
    try {
      doc = JSON.parse(input);
    } catch {
      return null;
    }
  }
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  if (!Array.isArray(doc.groups)) return null;
  return doc;
}

function groupSpans(group: ViewGroup): Span[] | null {
  if (Array.isArray(group?.line_spans)) {
    const spans: Span[] = [];
    for (const raw of group.line_spans) {
      const text = plainText(raw?.text);
      if (!text) continue;
      const span: Span = { text };
      if (typeof raw?.color === "string" && HEX_RE.test(raw.color)) span.color = raw.color;
      if (raw?.dim === true) span.dim = true;
      spans.push(span);
    }
    if (spans.length) return spans;
  }
  const done = Number(group?.done) || 0;
  const total = Number(group?.total) || 0;
  const filled = total ? Math.min(20, Math.max(0, Math.round((20 * done) / total))) : 0;
  const tail = plainText(group?.tail).trim();
  const fallback: Span[] = [
    { text: `⚙ ${plainText(group?.name) || "plan"} ` },
    { text: "▐", dim: true },
    { text: "█".repeat(filled) },
    { text: `${"░".repeat(20 - filled)}▌`, dim: true },
    { text: ` ${total ? `${done}/${total} (${Math.floor((100 * done) / total)}%)` : ""}${tail ? ` ${tail}` : ""}` },
  ].filter((s) => s.text.length > 0);
  return fallback.length ? fallback : null;
}

/** One row of spans per plan in flight, in the core renderer's order and colors; the first is cut `room` cells shorter. */
export function progressRows(input: unknown, width?: number, room = 0): Span[][] {
  const doc = parseProgressDoc(input);
  if (!doc) return [];
  const fit = typeof width === "number" && Number.isFinite(width) && width > 0
    ? Math.floor(width) : 0;
  const rows: Span[][] = [];
  for (const group of doc.groups as ViewGroup[]) {
    if (!group || typeof group !== "object") continue;
    let row = groupSpans(group);
    if (!row) continue;
    if (fit > 0) row = cutSpans(row, rows.length === 0 ? fit - room : fit);
    rows.push(row);
  }
  return rows;
}

/** The plain text equivalent of the rows (no ANSI escapes). */
export function progressLines(input: unknown, width?: number): string[] {
  return progressRows(input, width).map((row) => row.map((s) => s.text).join(""));
}

function sgrFor(span: Span): string {
  const parts: string[] = [];
  if (span.color && HEX_RE.test(span.color)) {
    const r = parseInt(span.color.slice(1, 3), 16);
    const g = parseInt(span.color.slice(3, 5), 16);
    const b = parseInt(span.color.slice(5, 7), 16);
    parts.push(`38;2;${r};${g};${b}`);
  }
  if (span.dim) parts.push("2");
  return parts.length ? `\u001b[${parts.join(";")}m` : "";
}

/** ANSI truecolor rows for the TUI widget and overlay. */
export function ansiRows(input: unknown, width?: number, room = 0): string[] {
  return progressRows(input, width, room).map((row) => {
    let line = "";
    for (const span of row) {
      const open = sgrFor(span);
      line += open ? `${open}${span.text}\u001b[0m` : span.text;
    }
    return line;
  });
}

function taskTitle(detail: any, taskId: unknown): string {
  if (!detail || typeof detail !== "object" || typeof taskId !== "string") return "";
  for (const stage of Array.isArray(detail.stages) ? detail.stages : []) {
    if (!stage || !Array.isArray(stage.tasks)) continue;
    for (const task of stage.tasks) {
      if (task && String(task.id) === taskId) return plainText(task.title);
    }
  }
  return "";
}

function statusWord(status: unknown): string {
  if (status === "done") return "done";
  if (status === "partial") return "partial";
  if (status === "open") return "open";
  return "unknown";
}

/** Detail lines for one plan: stage/task breakdown, gate counts, markers and sub-plans. */
export function detailLines(input: unknown, id?: string, width?: number): string[] {
  const doc = parseProgressDoc(input);
  if (!doc || !doc.groups.length) return [];
  const groups = doc.groups as ViewGroup[];
  let group: ViewGroup | undefined;
  if (id) group = groups.find((g) => g && g.id === id);
  if (!group) group = groups.find((g) => g && g.role === "pinned");
  if (!group) group = groups[0];
  const gid = group?.id;
  const detail = (gid && doc.details && typeof doc.details === "object" && !Array.isArray(doc.details)
    ? doc.details[gid] : null) ?? (doc.detail && group?.role === "pinned" ? doc.detail : null);
  const lines: string[] = [];
  const add = (line: string) => lines.push(line);
  add(`plan: ${plainText(group.name) || "plan"} [${plainText(group.role) || "plan"}] `
      + `${Number(group.done) || 0}/${Number(group.total) || 0}`);
  if (typeof group.plan === "string" && group.plan) add(`path: ${plainText(group.plan)}`);
  const stageBits: string[] = [];
  if (group.stage !== null && group.stage !== undefined) {
    stageBits.push(group.stage_count !== null && group.stage_count !== undefined
      ? `stage: ${group.stage}/${group.stage_count}` : `stage: ${group.stage}`);
  }
  if (group.phase) stageBits.push(`phase: ${group.phase}`);
  if (group.task) {
    const title = taskTitle(detail, group.task);
    stageBits.push(`task: ${group.task}${title ? ` ${title}` : ""}`);
  }
  if (stageBits.length) add(stageBits.join(" · "));
  if (group.gate_id) {
    let gate = `gate: ${plainText(group.gate_id)}`;
    if (group.phase === "gate" && group.remediation_round !== null
        && group.remediation_round !== undefined) {
      gate += ` round ${group.remediation_round}/${group.remediation_budget ?? "?"}`;
    }
    add(gate);
  }
  const markers: string[] = [];
  if (group.gate_blocked) markers.push("⊘ GATE BLOCKED");
  if (group.stage_order) markers.push("⊘ STAGE ORDER");
  if (group.status_lag) markers.push(`⚠ status lag ${group.status_lag}`);
  if (group.task_not_in_plan) markers.push("⚠ not in plan");
  if (group.recovered) markers.push("⚠ recovered");
  if (group.stale_hours !== null && group.stale_hours !== undefined) {
    markers.push(`stale ${group.stale_hours}h`);
  }
  if (group.blocked_note) markers.push(`blocked: ${plainText(group.blocked_note)}`);
  if (markers.length) add(`markers: ${markers.join(" · ")}`);
  if (detail && typeof detail === "object") {
    add("");
    const stages = Array.isArray(detail.stages) ? detail.stages : [];
    for (const stage of stages) {
      if (!stage || typeof stage !== "object") continue;
      const number = stage.number === null || stage.number === undefined ? "?" : stage.number;
      const name = stage.name ? ` ${plainText(stage.name)}` : "";
      // What matters leads on every row: a long name or title is cut at the pane's edge.
      add(`Stage ${number} (gate ${Number(stage.gate_checked) || 0}/${Number(stage.gate_total) || 0}):${name}`);
      for (const task of Array.isArray(stage.tasks) ? stage.tasks : []) {
        if (!task || typeof task !== "object") continue;
        add(`  [${statusWord(task.status)}] Task ${plainText(task.id) || "?"}: ${plainText(task.title)}`);
      }
    }
    const subplans = Array.isArray(detail.subplans) ? detail.subplans : [];
    if (subplans.length) {
      add("Sub-plans:");
      for (const sub of subplans) {
        if (!sub || typeof sub !== "object") continue;
        add(`  [${statusWord(sub.status)}]`
            + (sub.done !== null && sub.done !== undefined ? ` ${sub.done}/${sub.total ?? "?"}` : "")
            + ` Sub-plan ${sub.number ?? "?"}: ${plainText(sub.title)}`
            + (sub.name ? ` (${plainText(sub.name)})` : ""));
      }
    }
  } else {
    add("");
    add("(detail unavailable)");
  }
  const fit = typeof width === "number" && Number.isFinite(width) && width > 0
    ? Math.floor(width) : 0;
  return lines.map((line) => (fit > 0 ? cutPlain(line, fit) : line));
}

/** Plain text plan view for headless clients: every row plus the pinned plan's detail. */
export function fullTextView(input: unknown, width?: number): string {
  const doc = parseProgressDoc(input);
  if (!doc || !doc.groups.length) return "";
  const rows = progressLines(doc, width);
  const detail = detailLines(doc, undefined, width);
  return [...rows, "", ...detail].join("\n");
}

function resolveCommandName(base: string, taken: Set<string>): string {
  if (!taken.has(base)) return base;
  let candidate = `planning-${base}`;
  let n = 2;
  while (taken.has(candidate)) {
    candidate = `planning-${base}-${n}`;
    n++;
  }
  return candidate;
}

function describeCommand(command: any): string {
  const source = typeof command?.source === "string" ? command.source : "unknown";
  const path = command?.sourceInfo?.path;
  return typeof path === "string" && path ? `${source} (${path})` : source;
}

export type CommandInstall = {
  names: Record<string, string>;
  conflicts: string[];
};

/** Register plan-view and the utility routes without shadowing existing commands. */
export function installViewCommands(
  pi: any,
  options: { warn?: (message: string) => void; root?: string; view?: Pick<ViewRuntime, "setPane" | "setToggle"> } = {},
): CommandInstall {
  let existing: any[] = [];
  try {
    if (typeof pi?.getCommands === "function") {
      const list = pi.getCommands();
      if (Array.isArray(list)) existing = list;
    }
  } catch {
    existing = [];
  }
  const taken = new Set<string>();
  const owners = new Map<string, any>();
  for (const cmd of existing) {
    const name = typeof cmd?.name === "string" ? cmd.name : "";
    if (!name) continue;
    taken.add(name);
    owners.set(name, cmd);
    // Pi suffixes colliding extension commands (name:1, name:2); reserve the raw base
    // name too so another extension's command is not silently shadowed after sufficing.
    const raw = name.replace(/:\d+$/, "");
    if (raw && raw !== name && !taken.has(raw)) {
      taken.add(raw);
      owners.set(raw, cmd);
    }
  }
  const names: Record<string, string> = {};
  const conflicts: string[] = [];
  const warn = options.warn || ((message: string) => {
    try {
      process.stderr.write(`${message}\n`);
    } catch {
      /* stderr unavailable */
    }
  });
  const choose = (base: string): string => {
    const actual = resolveCommandName(base, taken);
    if (actual !== base) {
      const owner = owners.get(base);
      const message = `staged-planning: /${base} is already provided by ${describeCommand(owner)}; `
        + `registering /${actual} instead (the existing command is kept)`;
      conflicts.push(message);
      warn(message);
    }
    taken.add(actual);
    names[base] = actual;
    return actual;
  };
  const planViewName = choose(VIEW_COMMAND);
  let pane: PlanViewOverlay | null = null;
  let opening = false;
  const openPane = (ctx: any, doc: any, focus: boolean): void => {
    let placement: Record<string, any> = {};
    let mine: PlanViewOverlay | null = null;
    const release = () => {
      if (mine === null || pane !== mine) return;
      pane = null;
      options.view?.setPane(null);
    };
    const failed = () => {
      release();
      emitText(ctx, fullTextView(doc) || "no plan in flight");
    };
    try {
      // Never awaited by the command: it ends when the person closes the view.
      Promise.resolve(ctx.ui.custom(
        (tui: any, theme: any, keybindings: any, done: (value: any) => void) => {
          placement = paneOptions(Number(tui?.terminal?.columns) || 0);
          mine = new PlanViewOverlay({
            doc, tui, theme, keybindings, done, side: placement.nonCapturing === true, command: planViewName,
          });
          mine.dispose = release;
          pane = mine;
          options.view?.setPane(mine);
          return mine;
        },
        {
          overlay: true,
          overlayOptions: () => placement,
          onHandle: (handle: any) => {
            if (mine) mine.handle = handle;
            if (focus) handle?.focus?.();
          },
        },
      )).then(release, failed);
    } catch {
      failed();
    }
  };
  const planView = async (args: string, ctx: any) => {
    const folder = typeof ctx?.cwd === "string" && ctx.cwd ? ctx.cwd : process.cwd();
    const argText = typeof args === "string" ? args.trim() : "";
    const asText = argText.includes("--json") || argText.includes("--text") || ctx?.mode !== "tui"
      || !ctx?.ui || typeof ctx.ui.custom !== "function";
    if (!asText) {
      if (pane) {
        if (argText === "focus") pane.handle?.focus?.();
        else pane.done(undefined);
        return;
      }
      if (opening) return;
      opening = true;
    }
    const doc = await readProgressDoc(folder, options.root || "", VIEW_RENDER_TIMEOUT_MS);
    if (!asText) opening = false;
    if (argText.includes("--json")) {
      emitText(ctx, JSON.stringify(doc || { groups: [] }));
      return;
    }
    if (asText) {
      emitText(ctx, fullTextView(doc) || "no plan in flight");
      return;
    }
    const parsed = parseProgressDoc(doc);
    if (!parsed || parsed.groups.length === 0) {
      emitText(ctx, "no plan in flight");
      return;
    }
    openPane(ctx, parsed, argText === "focus");
  };
  pi.registerCommand(planViewName, {
    description: planViewName === VIEW_COMMAND
      ? "Open or close the plan beside the editor (focus: scroll it, --text: plain output)"
      : `Open or close the plan beside the editor (fallback for /${VIEW_COMMAND})`,
    handler: planView,
  });
  // Pi catches what a command throws; nobody would catch this, and Pi ends on an unhandled
  // error. A context goes stale when its session is replaced while the plan is being read.
  options.view?.setToggle((ctx) => {
    planView("", ctx).catch(() => { opening = false; });
  });
  for (const [base, skill] of Object.entries(VIEW_SKILL_ROUTES)) {
    const actual = choose(base);
    pi.registerCommand(actual, {
      description: actual === base
        ? `Route to the bundled ${skill} skill with the given operation and arguments`
        : `Route to the bundled ${skill} skill (fallback for /${base})`,
      handler: async (args: string, ctx: any) => {
        const line = `/skill:${skill}${typeof args === "string" && args.trim() ? ` ${args.trim()}` : ""}`;
        try {
          if (typeof pi.sendUserMessage === "function") {
            pi.sendUserMessage(line, { expandPromptTemplates: true });
          } else if (ctx?.hasUI && ctx?.ui?.notify) {
            ctx.ui.notify(line, "info");
          }
        } catch (error) {
          const reason = error instanceof Error ? error.message : String(error);
          if (ctx?.hasUI && ctx?.ui?.notify) ctx.ui.notify(`could not route ${line}: ${reason}`, "error");
        }
      },
    });
  }
  return { names, conflicts };
}

function emitText(ctx: any, text: string): void {
  const value = String(text ?? "");
  if (ctx?.hasUI && ctx?.ui && typeof ctx.ui.notify === "function") {
    try {
      ctx.ui.notify(value, "info");
      return;
    } catch {
      /* fall through to a plain stream */
    }
  }
  try {
    if (ctx?.mode === "print") process.stdout.write(`${value}\n`);
    else process.stderr.write(`${value}\n`);
  } catch {
    /* nowhere left to print */
  }
}

const SIDE_MIN_COLUMNS = 100;
const VIEW_ROWS = 20;

/** Where the plan view goes: beside the editor when there is room, else centred with the keyboard. */
export function paneOptions(columns: number): Record<string, any> {
  return columns >= SIDE_MIN_COLUMNS
    ? { anchor: "top-right", width: "45%", nonCapturing: true, margin: 1 }
    : { anchor: "center", width: "80%", maxHeight: 24 };
}

/**
 * The plan-view overlay. Beside the editor (`side`) it stays open while the person types:
 * `handle` is Pi's overlay handle, and Esc gives the keyboard back through it.
 */
export class PlanViewOverlay {
  doc: any;
  groups: ViewGroup[];
  selected: number;
  tui: any;
  theme: any;
  keybindings: any;
  done: (value: any) => void;
  side: boolean;
  command: string;
  handle: any = null;
  /** Pi calls this when the overlay goes away, also on a reload that never calls `done`. */
  dispose: () => void = () => {};
  scroll = 0;
  private picked = false;
  private cachedFocus = false;
  private cachedHeight = 0;
  private cachedWidth = 0;
  private cachedLines: string[] | null = null;

  constructor(input: {
    doc: any;
    tui?: any;
    theme?: any;
    keybindings?: any;
    done?: (value: any) => void;
    side?: boolean;
    command?: string;
  }) {
    this.doc = input.doc;
    this.groups = Array.isArray(input.doc?.groups) ? input.doc.groups : [];
    this.selected = this.pinnedIndex();
    this.side = input.side === true;
    this.command = input.command || VIEW_COMMAND;
    this.tui = input.tui;
    this.theme = input.theme;
    this.keybindings = input.keybindings;
    this.done = input.done || (() => {});
  }

  private pinnedIndex(): number {
    return Math.max(0, this.groups.findIndex((g) => g && g.role === "pinned"));
  }

  /** Shows a newer document: on the plan the person picked while it is in flight, else on the run's. */
  setDoc(doc: any): void {
    const id = this.groups[this.selected]?.id;
    this.doc = doc;
    this.groups = Array.isArray(doc?.groups) ? doc.groups : [];
    const same = this.picked ? this.groups.findIndex((g) => g && g.id === id) : -1;
    this.selected = same >= 0 ? same : this.pinnedIndex();
    this.redraw();
  }

  invalidate(): void {
    this.cachedWidth = 0;
    this.cachedLines = null;
  }

  private redraw(): void {
    this.invalidate();
    try {
      this.tui?.requestRender?.();
    } catch {
      /* render request is best-effort */
    }
  }

  // Beside the editor the view, with its head and foot, takes at most half the screen: the
  // prompt grows upwards from the bottom and must not run under it.
  private viewHeight(): number {
    const rows = Number(this.tui?.terminal?.rows);
    return this.side && rows > 0 ? Math.max(3, Math.min(VIEW_ROWS, Math.floor(rows / 2) - 2)) : VIEW_ROWS;
  }

  private headAndFoot(range: string): [string, string] {
    const plans = this.groups.length > 1 ? "↑/↓ plan · " : "";
    if (!this.side) {
      return ["Plan view — ↑/↓ select, PgUp/PgDn scroll, Enter close, Esc close",
        `${plans}PgUp/PgDn scroll · Enter/Esc close${range}`];
    }
    return [`Plan view${range}`, this.cachedFocus
      ? `${plans}PgUp/PgDn · Esc editor · q close`
      : `/${this.command} focus: scroll · /${this.command}: close`];
  }

  render(width: number): string[] {
    const w = typeof width === "number" && Number.isFinite(width) && width > 0
      ? Math.floor(width) : 80;
    const focused = this.side && this.handle?.isFocused?.() === true;
    const viewHeight = this.viewHeight();
    if (this.cachedLines && this.cachedWidth === w && this.cachedFocus === focused
        && this.cachedHeight === viewHeight) return this.cachedLines;
    this.cachedFocus = focused;
    this.cachedHeight = viewHeight;
    const accent = (text: string) =>
      (this.theme?.fg ? this.theme.fg("accent", text) : text);
    const dim = (text: string) =>
      (this.theme?.dim ? this.theme.dim(text) : (this.theme?.fg ? this.theme.fg("dim", text) : text));
    const doc = { ...this.doc, groups: this.groups };
    const rows = progressRows(doc);
    const content: string[] = [];
    for (let i = 0; i < this.groups.length; i++) {
      const selected = i === this.selected;
      const prefix = selected ? accent("▶ ") : "  ";
      const row = ansiRows({ ...this.doc, groups: [this.groups[i]] }, Math.max(0, w - 2))[0]
        || (rows[i] || []).map((s) => s.text).join("");
      content.push(truncateAnsi(`${prefix}${row}`, w));
    }
    const selectedGroup = this.groups[this.selected];
    if (selectedGroup) {
      content.push(truncateAnsi(dim("─".repeat(Math.max(1, Math.min(w, 40)))), w));
      const detail = detailLines(doc, selectedGroup.id, Math.max(0, w - 2));
      for (const line of detail) content.push(truncateAnsi(`  ${line}`, w));
    } else {
      content.push(truncateAnsi("  no plan in flight", w));
    }
    // The overlay is a scrollable viewport, not the widget's fixed 10-line cap:
    // long details and master sub-plan registers stay reachable with PgUp/PgDn.
    const maxScroll = Math.max(0, content.length - viewHeight);
    if (this.scroll > maxScroll) this.scroll = maxScroll;
    if (this.scroll < 0) this.scroll = 0;
    const visible = content.slice(this.scroll, this.scroll + viewHeight);
    const range = content.length > viewHeight
      ? ` lines ${this.scroll + 1}-${Math.min(content.length, this.scroll + viewHeight)}/${content.length}`
      : "";
    const [head, footer] = this.headAndFoot(range);
    const out = [
      truncateAnsi(accent(head), w),
      ...visible,
      truncateAnsi(dim(footer), w),
    ];
    this.cachedWidth = w;
    this.cachedLines = out;
    return out;
  }

  private ensureSelectedVisible(): void {
    const viewHeight = this.viewHeight();
    if (this.selected < this.scroll) this.scroll = this.selected;
    else if (this.selected >= this.scroll + viewHeight) {
      this.scroll = this.selected - viewHeight + 1;
    }
  }

  handleInput(data: string): void {
    const matches = (action: string, fallback: string): boolean => {
      try {
        if (this.keybindings && typeof this.keybindings.matches === "function"
            && this.keybindings.matches(data, action)) {
          return true;
        }
      } catch {
        /* fall through */
      }
      return data === fallback;
    };
    let changed = true;
    if (matches("tui.select.up", "\u001b[A") || data === "k") {
      this.picked = true;
      if (this.groups.length) {
        this.selected = (this.selected - 1 + this.groups.length) % this.groups.length;
      }
      this.ensureSelectedVisible();
    } else if (matches("tui.select.down", "\u001b[B") || data === "j") {
      this.picked = true;
      if (this.groups.length) this.selected = (this.selected + 1) % this.groups.length;
      this.ensureSelectedVisible();
    } else if (matches("tui.select.pageUp", "\u001b[5~") || data === "u") {
      this.scroll = Math.max(0, this.scroll - (this.viewHeight() - 1));
    } else if (matches("tui.select.pageDown", "\u001b[6~") || data === "d" || data === " ") {
      this.scroll += this.viewHeight() - 1;
    } else if (data === "g") {
      this.scroll = 0;
    } else if (data === "G") {
      this.scroll = Number.MAX_SAFE_INTEGER;
    } else if (this.side && (matches("tui.select.cancel", "\u001b")
        || matches("tui.select.confirm", "\r") || data === "\n")) {
      this.handle?.unfocus?.();
    } else if (matches("tui.select.confirm", "\r") || data === "\n") {
      this.done(this.groups[this.selected]?.id ?? null);
      return;
    } else if (matches("tui.select.cancel", "\u001b") || data === "q") {
      this.done(undefined);
      return;
    } else {
      changed = false;
    }
    if (changed) this.redraw();
  }
}

/** Read the core renderer's JSON document for `folder`, bounded by `timeoutMs`. */
export function readProgressDoc(
  folder: string,
  packageRoot: string,
  timeoutMs: number = VIEW_RENDER_TIMEOUT_MS,
  env: Record<string, string | undefined> = process.env,
  python?: string,
): Promise<any | null> {
  return new Promise((resolve) => {
    try {
      if (!folder || !packageRoot) return resolve(null);
      const script = join(packageRoot, "skills", "executing-plans", "scripts", "plan-progress.py");
      const bound = Number.isFinite(timeoutMs) && timeoutMs > 0
        ? Math.max(50, Math.floor(timeoutMs)) : VIEW_RENDER_TIMEOUT_MS;
      const child = execFile(
        python || env?.PYTHON || "python3",
        ["-B", script, "--json"],
        {
          cwd: folder,
          timeout: bound,
          maxBuffer: 4 * 1024 * 1024,
          env: { ...process.env, ...env, PYTHONDONTWRITEBYTECODE: "1" },
          windowsHide: true,
        },
        (err, stdout) => {
          if (err) return resolve(null);
          try {
            const doc = JSON.parse(String(stdout || ""));
            resolve(parseProgressDoc(doc));
          } catch {
            resolve(null);
          }
        },
      );
      child.on("error", () => resolve(null));
      try {
        child.stdin?.end(JSON.stringify({ cwd: folder }));
      } catch {
        /* closed stdin is fine */
      }
    } catch {
      resolve(null);
    }
  });
}

class ProgressWidget {
  doc: any = null;
  tui: any = null;
  /** Opens or closes the plan view; with none there is no button. */
  onButton: (() => void) | null = null;
  // The first of the button's cells on the first row, or -1 when it is not drawn.
  private buttonAt = -1;
  private cachedKey = "";
  private cachedLines: string[] | null = null;

  setDoc(doc: any): void {
    this.doc = doc;
  }

  setTui(tui: any): void {
    this.tui = tui;
  }

  invalidate(): void {
    this.cachedLines = null;
  }

  dispose(): void {
    this.tui = null;
  }

  // Pi hands a widget its clicks in fullscreen mode; in regular mode the terminal keeps the mouse.
  private hasButton(width: number): boolean {
    return this.onButton !== null && this.tui?.mode === "fullscreen" && width >= BUTTON_FROM;
  }

  render(width: number): string[] {
    const button = this.hasButton(width);
    const key = `${width} ${button}`;
    if (this.cachedLines && this.cachedKey === key) return this.cachedLines;
    const lines = ansiRows(this.doc, width, button ? BUTTON.length + 1 : 0).slice(0, MAX_DISPLAY_LINES);
    this.buttonAt = -1;
    if (button && lines.length) {
      this.buttonAt = textWidth(lines[0]) + 1;
      lines[0] += ` ${BUTTON}`;
    }
    this.cachedKey = key;
    this.cachedLines = lines;
    return lines;
  }

  /**
   * A left click on the button's own cells. Pi sends the click to the component that took the
   * press, so both are taken there and nothing is anywhere else: text on the bar can still be
   * selected. `focus` is never asked for, so the editor keeps the keyboard.
   */
  handleMouse(event: any): { handled: true } | undefined {
    if (event?.button !== "left" || (event.type !== "press" && event.type !== "click")) return undefined;
    if (!this.hasButton(event.width) || this.buttonAt < 0 || event.y !== 0
        || event.x < this.buttonAt || event.x >= this.buttonAt + BUTTON.length) return undefined;
    if (event.type === "click") this.onButton?.();
    return { handled: true };
  }
}

export type ViewRuntimeOptions = {
  packageRoot: string;
  pollMs?: number;
  timeoutMs?: number;
  env?: Record<string, string | undefined>;
  python?: string;
  readDoc?: (folder: string, timeoutMs: number) => Promise<any | null>;
};

export type ViewRuntime = {
  readonly key: string;
  start(ctx: any): Promise<void>;
  refreshNow(): Promise<boolean>;
  requestRefresh(): void;
  /** The open plan view, which gets every newer document, or null when none is open. */
  setPane(pane: Pick<PlanViewOverlay, "setDoc" | "done"> | null): void;
  /** What a click on the bar's button runs, on the session's context. Without it there is no button. */
  setToggle(toggle: (ctx: any) => void): void;
  stop(): void;
  isRunning(): boolean;
};

/**
 * One widget controller per extension load/session. It mounts a single setWidget key
 * above the editor (or plain lines in RPC), polls externally edited state on a bounded
 * interval, redraws on tool results, and releases its timer and own key on stop.
 */
export function createViewRuntime(options: ViewRuntimeOptions): ViewRuntime {
  const key = VIEW_WIDGET_KEY;
  const pollMs = typeof options.pollMs === "number" && Number.isFinite(options.pollMs)
      && options.pollMs > 0 ? Math.max(10, Math.floor(options.pollMs)) : VIEW_POLL_MS;
  const timeoutMs = typeof options.timeoutMs === "number" && Number.isFinite(options.timeoutMs)
      && options.timeoutMs > 0 ? Math.max(50, Math.floor(options.timeoutMs)) : VIEW_RENDER_TIMEOUT_MS;
  const readDoc = options.readDoc || ((folder: string, limit: number) =>
    readProgressDoc(folder, options.packageRoot, limit, options.env, options.python));
  let ctxRef: any = null;
  let mode: "tui" | "rpc" | "none" = "none";
  let timer: ReturnType<typeof setInterval> | null = null;
  let busy = false;
  let pending = false;
  let stopped = false;
  let mounted = false;
  let rpcShown = false;
  let rpcLast = "";
  let component: ProgressWidget | null = null;
  let lastKey = "";
  let pane: Pick<PlanViewOverlay, "setDoc" | "done"> | null = null;
  let paneKey = "";
  let toggle: ((ctx: any) => void) | null = null;

  const setPane: ViewRuntime["setPane"] = (next) => {
    pane = next;
    paneKey = "";
  };

  const clearWidget = () => {
    if (!ctxRef?.ui || typeof ctxRef.ui.setWidget !== "function") return;
    try {
      if (mounted || rpcShown) ctxRef.ui.setWidget(key, undefined);
    } catch {
      /* clearing is best-effort */
    }
    mounted = false;
    rpcShown = false;
    rpcLast = "";
  };

  const applyDoc = (doc: any): boolean => {
    const valid = parseProgressDoc(doc);
    if (!valid) return false;
    if (pane) {
      // The view shows every stage and task, so it follows changes the bar's rows do not carry.
      const whole = JSON.stringify(valid);
      if (whole !== paneKey) {
        paneKey = whole;
        pane.setDoc(valid);
      }
    }
    const serialized = JSON.stringify(valid.groups) + "|" + JSON.stringify(valid.palette || {});
    if (serialized === lastKey) return false;
    lastKey = serialized;
    const rows = progressRows(valid);
    if (mode === "tui") {
      if (rows.length === 0) {
        clearWidget();
        component?.setDoc(valid);
        component?.invalidate();
        return true;
      }
      if (!component) component = new ProgressWidget();
      component.onButton = toggle && (() => toggle?.(ctxRef));
      component.setDoc(valid);
      component.invalidate();
      if (!mounted) {
        try {
          ctxRef.ui.setWidget(
            key,
            (tui: any) => {
              component?.setTui(tui);
              return component;
            },
            { placement: "aboveEditor" },
          );
          mounted = true;
        } catch {
          mounted = false;
        }
      } else {
        try {
          component.tui?.requestRender?.();
        } catch {
          /* render request is best-effort */
        }
      }
      return true;
    }
    if (mode === "rpc") {
      if (rows.length === 0) {
        clearWidget();
        return true;
      }
      const lines = progressLines(valid);
      const plainKey = JSON.stringify(lines);
      if (plainKey !== rpcLast || !rpcShown) {
        try {
          ctxRef.ui.setWidget(key, lines, { placement: "aboveEditor" });
          rpcShown = true;
          rpcLast = plainKey;
        } catch {
          rpcShown = false;
        }
      }
      return true;
    }
    return false;
  };

  const refreshNow = async (): Promise<boolean> => {
    if (mode === "none" || stopped) return false;
    if (busy) {
      pending = true;
      return false;
    }
    busy = true;
    let changed = false;
    try {
      const folder = typeof ctxRef?.cwd === "string" && ctxRef.cwd
        ? ctxRef.cwd : process.cwd();
      const doc = await readDoc(folder, timeoutMs);
      if (stopped || mode === "none") return false;
      if (doc !== null && doc !== undefined) changed = applyDoc(doc);
    } catch {
      /* fail open: keep the previous bar */
    } finally {
      busy = false;
      if (pending && !stopped && mode !== "none") {
        pending = false;
        void refreshNow();
      }
    }
    return changed;
  };

  const requestRefresh = () => {
    if (mode === "none" || stopped) return;
    if (busy) {
      pending = true;
      return;
    }
    void refreshNow();
  };

  const start = async (ctx: any): Promise<void> => {
    if (timer !== null) {
      await refreshNow();
      return;
    }
    ctxRef = ctx;
    stopped = false;
    lastKey = "";
    const hasUI = Boolean(ctx?.hasUI && ctx?.ui);
    const ctxMode = ctx?.mode;
    if (!hasUI || ctxMode === "print" || ctxMode === "json") {
      mode = "none";
      return;
    }
    mode = ctxMode === "rpc" ? "rpc" : "tui";
    timer = setInterval(() => {
      void refreshNow();
    }, pollMs);
    await refreshNow();
  };

  const stop = () => {
    stopped = true;
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
    pending = false;
    clearWidget();
    const open = pane;
    setPane(null);
    try {
      open?.done(undefined);
      component?.dispose?.();
    } catch {
      /* ignore */
    }
    component = null;
    lastKey = "";
    mode = "none";
    ctxRef = null;
  };

  return {
    key,
    start,
    refreshNow,
    requestRefresh,
    setPane,
    setToggle: (next) => { toggle = next; },
    stop,
    isRunning: () => timer !== null,
  };
}
