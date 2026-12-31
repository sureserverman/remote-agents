/** @jsxImportSource @opentui/solid */
// The plan progress bar in OpenCode's TUI: one line per plan in flight, directly above
// the prompt (session.composer.top), redrawn every 2 s. Each line is the status line
// Claude Code shows, piece for piece: the tree glyph under a master, the names padded to
// one column, the 20-cell bar, the counts, the stage and task, in the renderer's colours.
//
// Measured on opencode 2.6.4 (scripts/probes/statusline-surfaces-probe.sh): the binary
// serves `@opencode/plugin/tui` itself; every slot below the prompt shares one row with the
// location and OpenCode's hints, which squeezed the bar, while session.composer.top is a
// full-width column of its own. It exists in a session only, so the home screen shows no
// bar. A timer updating a Solid signal redraws the slot, and the box's onSizeChange (the
// hook OpenCode's own components measure with) gives the width a longer line is cut to;
// a shorter line is never stretched. A piece's colour is a <span> style, its `fg` a
// `#rrggbb` and its `attributes` OpenTUI's dim bit. The logic is in progress-lines.ts,
// where Node's test runner can reach it.
//
// /plan-view opens the whole plan in OpenCode's session panel, beside the chat (measured on
// 2.6.7: the host gives it half of 170 columns, and the whole screen under 108). The panel
// draws the document the bar's timer already reads; its rows come from pane-lines.ts. The
// bar's first row ends in a [ Plan ] button that runs the same command. A build with no
// session panels gets the bar, with no command and no button.
import { Plugin } from "@opencode/plugin/tui";
import { createMemo, createSignal, For, Show } from "solid-js";
import { fileURLToPath } from "node:url";
import { paneRows, panelSupported } from "./pane-lines.ts";
import { BUTTON, buttonFits, progressRows, readProgressDoc, type Span } from "./progress-lines.ts";

const PACKAGE_ROOT = fileURLToPath(new URL("../", import.meta.url)).replace(/\/+$/, "");
const SLOT = "session.composer.top";
const PANEL_SLOT = "session.panel";
const PANEL = "staged-planning.plan";
const COMMAND = "staged-planning.plan-view";
const EVERY_MS = 2000;
// OpenTUI's text attribute bits (OT_ATTR_DIM in the 2.6.4 binary).
const DIM = 2;

const styleOf = (s: Span): Record<string, unknown> => {
  const style: Record<string, unknown> = {};
  if (s.color) style.fg = s.color;
  if (s.dim) style.attributes = DIM;
  return style;
};

export default Plugin.define({
  id: "staged-planning.progress",
  setup(context: any) {
    const [doc, setDoc] = createSignal<unknown>(null);
    // 0 until the box is laid out, which cuts nothing.
    const [width, setWidth] = createSignal(0);
    const button = createMemo(() => panelSupported(context) && buttonFits(width()));
    const rows = createMemo(() => progressRows(doc(), width(), button()));
    // The last document the renderer gave: a read that fails leaves the panel as it was.
    const [paneDoc, setPaneDoc] = createSignal<unknown>(null);
    let busy = false;
    const folder = (): string => {
      const loc = context?.location;
      if (typeof loc === "string" && loc) return loc;
      if (loc && typeof loc.directory === "string") return loc.directory;
      return process.cwd();
    };
    const refresh = async () => {
      if (busy) return;
      busy = true;
      try {
        const next = await readProgressDoc(folder(), PACKAGE_ROOT);
        setDoc(next);
        if (next !== null) setPaneDoc(next);
      } finally {
        busy = false;
      }
    };
    void refresh();
    const timer = setInterval(() => void refresh(), EVERY_MS);
    // OpenCode sends a release to whatever is under the pointer: with any button, and at the end
    // of a text selection made elsewhere. Only a left click is asking for the plan. The button's
    // own text is not selectable, so a press on it starts no selection.
    const onButton = (e: any) => {
      if (e?.button === 0 && !e.isDragging) context.keymap.dispatch?.(COMMAND);
    };
    // No plan in flight renders no node at all, so the prompt keeps its place.
    context.ui.slot({
      append: SLOT,
      render: () => (
        <Show when={rows().length > 0}>
          <box width="100%" flexDirection="column" onSizeChange={function (this: any) { setWidth(this.width); }}>
            <For each={rows()}>
              {(row, i) => (
                <box flexDirection="row">
                  <text>
                    <For each={row}>{(s) => <span style={styleOf(s)}>{s.text}</span>}</For>
                  </text>
                  <Show when={i() === 0 && button()}>
                    <text flexShrink={0} marginLeft={1} selectable={false} onMouseUp={onButton}>{BUTTON}</text>
                  </Show>
                </box>
              )}
            </For>
          </box>
        </Show>
      ),
    });
    if (panelSupported(context)) {
      const scrollHint = (): string => {
        const key = context.keymap.shortcuts?.("pane.focus.right")?.[0];
        return `${key ? `${key} to scroll here · ` : ""}/plan-view close`;
      };
      const PlanPanel = (props: { panel: any }) => {
        // OpenCode runs a panel's own keys only while the panel holds the keyboard. The scroll
        // keys are bound here too: given the keyboard beside the chat, the scrollbox itself
        // never gets them (2.6.7).
        let box: any;
        const key = (id: string, bind: string, run: () => void) =>
          ({ id: `staged-planning.plan-view.${id}`, bind, run });
        context.keymap.layer(() => ({
          commands: [
            key("close", "q", () => props.panel.close()),
            key("up", "up", () => box?.scrollBy(-1)),
            key("down", "down", () => box?.scrollBy(1)),
            key("page-up", "pageup", () => box?.scrollBy(-0.5, "viewport")),
            key("page-down", "pagedown", () => box?.scrollBy(0.5, "viewport")),
            key("home", "home", () => box?.scrollTo(0)),
            key("end", "end", () => box?.scrollTo(box.scrollHeight)),
          ],
        }));
        return (
          <box flexGrow={1} minHeight={0} flexDirection="column">
            <scrollbox ref={(el: any) => { box = el; }} flexGrow={1} minHeight={0}>
              <For each={paneRows(paneDoc(), props.panel.width - 2)}>
                {(row) => (
                  <text>
                    <For each={row}>{(s) => <span style={styleOf(s)}>{s.text}</span>}</For>
                  </text>
                )}
              </For>
            </scrollbox>
            <text flexShrink={0}>
              <span style={{ attributes: DIM }}>{props.panel.focused ? "↑/↓ scroll · q close" : scrollHint()}</span>
            </text>
          </box>
        );
      };
      context.ui.slot({
        append: PANEL_SLOT,
        render: (panel: any) => (
          <Show when={panel.name === PANEL}>
            <PlanPanel panel={panel} />
          </Show>
        ),
      });
      context.keymap.layer(() => ({
        mode: "global",
        commands: [{
          id: COMMAND,
          title: "Plan view",
          group: "Planning",
          palette: true,
          slash: { name: "plan-view" },
          run: () => {
            if (context.ui.panel.current()?.name === PANEL) {
              context.ui.panel.close();
            } else if (!context.ui.panel.open(PANEL)) {
              context.ui.toast.show({ message: "Open a session to see the plan view", variant: "info" });
            } else {
              // OpenCode gives a panel it opens the keyboard. This is its own "Focus session
              // pane" command, off while the panel fills the screen: beside the chat the
              // person goes on typing, and full screen the panel keeps its keys.
              context.keymap.dispatch?.("pane.focus.left");
            }
          },
        }],
      }));
    }
    return () => clearInterval(timer);
  },
});
