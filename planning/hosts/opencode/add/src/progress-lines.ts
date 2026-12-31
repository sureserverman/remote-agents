// The plan progress bar as rows of coloured spans, for the TUI slot in tui.tsx.
//
// Everything that can be decided without a screen lives here, so Node's test runner
// covers it: reading what plan-progress.py --json prints (the renderer every host ships)
// and turning each plan in flight into the row the slot draws. A row is the renderer's
// own `line_spans`: the status line as Claude Code shows it, with the tree glyph under a
// master, the names padded to one column, the 20-cell bar, the counts, and the stage and
// task, each piece in the renderer's colour. Nothing is laid out again here, so the bar
// is the same on every host. No plan in flight, or a renderer that fails or is slow,
// gives no rows, and the slot then draws nothing.
import { execFile } from "node:child_process";
import { join } from "node:path";

export const BAR_WIDTH = 20;
// plan-progress.py waits up to 3 s for a slow records home before drawing without it
// (its CHILD_DEADLINE_S), so its callers allow 5 s, as statusline-chain.sh does.
export const RENDER_TIMEOUT_MS = 5000;

/** One piece of a row: its text, a `#rrggbb` colour or none, and whether it is dimmed. */
export type Span = { text: string; color?: string; dim?: boolean };
type Group = { name?: unknown; done?: unknown; total?: unknown; tail?: unknown; line_spans?: unknown };

// A span colour is the renderer's `#rrggbb` or nothing: no other string reaches the screen.
const HEX = /^#[0-9a-f]{6}$/i;
// Controls, invisible format characters and lone surrogates: the classes the renderer's
// plain() drops. A name or a task description is text somebody else wrote.
const CONTROL = /[\p{Cc}\p{Cf}\p{Cs}]/gu;
const plain = (s: unknown): string => (typeof s === "string" ? s.replace(CONTROL, "") : "");

// Terminal cells a character takes: 2 for East Asian wide and fullwidth characters and
// for emoji drawn as emoji, 0 for combining marks and variation selectors, 1 otherwise.
// The bar's own glyphs (⚙ ▐ █ ░ ▌ ▶ ├ └ ─ …) are 1, as a 2.6.4 pane measured them.
const WIDE = /[\u1100-\u115f\u2e80-\u303e\u3041-\u33ff\u3400-\u4dbf\u4e00-\u9fff\ua000-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6\u{20000}-\u{3fffd}]|\p{Emoji_Presentation}/u;
const ZERO = /\p{M}|[\ufe00-\ufe0f]/u;
const cellOf = (c: string): number => (ZERO.test(c) ? 0 : WIDE.test(c) ? 2 : 1);
const cellsOf = (s: string): number => Array.from(s).reduce((n, c) => n + cellOf(c), 0);

/** `s` cut to at most `n` cells, ending with "…" when anything was cut. */
function cut(s: string, n: number): string {
  if (cellsOf(s) <= n) return s;
  let out = "";
  let used = 0;
  for (const c of Array.from(s)) {
    if (used + cellOf(c) > n - 1) break;
    out += c;
    used += cellOf(c);
  }
  return n <= 0 ? "" : out + "…";
}

/** `spans` cut to at most `n` cells, the last kept one ending with "…" when anything was cut. */
function cutSpans(spans: Span[], n: number): Span[] {
  if (spans.reduce((sum, s) => sum + cellsOf(s.text), 0) <= n) return spans;
  const out: Span[] = [];
  let room = Math.max(0, n);
  for (const s of spans) {
    if (room <= 0) break;
    const w = cellsOf(s.text);
    if (w <= room) {
      out.push(s);
      room -= w;
    } else {
      out.push({ ...s, text: cut(s.text, room) });
      room = 0;
    }
  }
  // Cut exactly at a span's end: the row still has to say it was cut.
  const last = out[out.length - 1];
  if (last && !last.text.endsWith("…")) {
    const kept = cut(last.text + " ", cellsOf(last.text));
    if (kept) out[out.length - 1] = { ...last, text: kept };
  }
  return out;
}

// The renderer's `line_spans`, each text made plain and each colour a `#rrggbb` or none.
function lineSpans(g: Group): Span[] | null {
  if (!Array.isArray(g.line_spans)) return null;
  const out: Span[] = [];
  for (const s of g.line_spans as any[]) {
    const text = plain(s?.text);
    if (!text) continue;
    const span: Span = { text };
    if (typeof s?.color === "string" && HEX.test(s.color)) span.color = s.color;
    if (s?.dim === true) span.dim = true;
    out.push(span);
  }
  return out.length ? out : null;
}

// A renderer from before `line_spans`: the same pieces in the same order, uncoloured,
// with no shared name column and no tree glyph, since it sent neither.
function plainRow(g: Group): Span[] {
  const done = Number(g.done) || 0;
  const total = Number(g.total) || 0;
  const pct = total ? Math.floor((100 * done) / total) : 0;
  const filled = total ? Math.min(BAR_WIDTH, Math.max(0, Math.round((BAR_WIDTH * done) / total))) : 0;
  const tail = plain(g.tail).trim();
  return [
    { text: `⚙ ${plain(g.name) || "plan"} ` },
    { text: "▐", dim: true },
    { text: "█".repeat(filled) },
    { text: "░".repeat(BAR_WIDTH - filled) + "▌", dim: true },
    { text: ` ${done}/${total} (${pct}%)${tail ? " " + tail : ""}` },
  ].filter((s) => s.text !== "");
}

/** The button that opens the whole plan: it ends the bar's first row. */
export const BUTTON = "[ Plan ]";
// The button and the space before it, kept off the first row's text.
const BUTTON_CELLS = BUTTON.length + 1;
// A narrower bar has no button, as on Claude Code: the row keeps the whole width.
const BUTTON_FROM = 24;

/** Whether a bar `width` cells wide draws the button; false until the width is known. */
export function buttonFits(width?: number): boolean {
  return typeof width === "number" && width >= BUTTON_FROM;
}

/**
 * One row of spans per plan in `doc` (plan-progress.py --json output, as text or parsed).
 *
 * A row is the status line's own text. With a `width`, a row longer than it is cut to
 * that many cells and ends with "…"; a shorter one is left as it is, never stretched.
 * With `button`, the first row is cut to leave the button its place.
 */
export function progressRows(doc: unknown, width?: number, button = false): Span[][] {
  let data: any = doc;
  if (typeof doc === "string") {
    try {
      data = JSON.parse(doc);
    } catch {
      return [];
    }
  }
  const fit = typeof width === "number" && Number.isFinite(width) && width > 0 ? Math.floor(width) : 0;
  const groups: Group[] = Array.isArray(data?.groups) ? data.groups : [];
  return groups.map((g, i) => {
    const row = lineSpans(g) ?? plainRow(g);
    return fit ? cutSpans(row, button && i === 0 ? fit - BUTTON_CELLS : fit) : row;
  });
}

/** The rows of progressRows() as plain text lines. */
export function progressLines(doc: unknown, width?: number): string[] {
  return progressRows(doc, width).map((row) => row.map((s) => s.text).join(""));
}

/** The renderer inside the installed package. */
export function rendererPath(packageRoot: string): string {
  return join(packageRoot, "skills", "executing-plans", "scripts", "plan-progress.py");
}

/** What the package's renderer prints for `folder`, parsed; null on any failure. */
export function readProgressDoc(folder: string, packageRoot: string,
                                timeoutMs: number = RENDER_TIMEOUT_MS): Promise<unknown> {
  return new Promise((resolve) => {
    try {
      const child = execFile("python3", [rendererPath(packageRoot), "--json"],
        { cwd: folder, timeout: timeoutMs, maxBuffer: 1 << 20 },
        (err, stdout) => {
          if (err) return resolve(null);
          try {
            resolve(JSON.parse(stdout));
          } catch {
            resolve(null);
          }
        });
      child.stdin?.end(JSON.stringify({ cwd: folder }));
    } catch {
      resolve(null);
    }
  });
}

/** The lines for `folder`, read from the package's renderer; [] on any failure. */
export async function readProgress(folder: string, packageRoot: string,
                                   timeoutMs: number = RENDER_TIMEOUT_MS): Promise<string[]> {
  return progressLines(await readProgressDoc(folder, packageRoot, timeoutMs));
}
