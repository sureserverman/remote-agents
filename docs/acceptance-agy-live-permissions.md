# Antigravity's permission pages, measured (2026-12-28)

Antigravity CLI 1.6.4 (`agy`) on Linux, `--no-server`, on the owner's login and home in a
throwaway folder, driven in a private tmux server opened with `scripts/dev/drill_tmux.sh`
with its own `TMUX_TMPDIR`. No message was sent, so no model turn ran. The owner's own
`~/.gemini/antigravity-cli/settings.json` was copied before the drill and put back after it.

Verdict: saved to its settings

Quota before: `agy usage --json`, Gemini Models / gemini-weekly remaining_fraction
0.00802799966186285 (0.80% left, reset 2026-12-30T20:28:14Z)

Quota after: `agy usage --json`, Gemini Models / gemini-weekly remaining_fraction
0.00802799966186285 (0.80% left, reset 2026-12-30T20:28:14Z) — unchanged; no turn was sent

Settings file unchanged: yes after restore — `/home/user/.gemini/antigravity-cli/settings.json`
sha256 `1cb43c04174aef870e44f6d26468794220b884c145302535d9f089036942fda0` before and after.
It changed during the drill (for example `7f409b8bfd3e5ffef77abc3bba2ecb04a94fdb9f54a151e1441187159910d905`
after the trust answer, `dc347f4f7304c695c1d0e70402f531f51430a3c99fb2a4a3aa2741c1e15d5721`
after changing Agent Mode) and was restored from the copy taken first. The drill's trust
answer and the pages also touched two other files: `~/.gemini/config/config.json` was
restored byte for byte (165 bytes), and the newly created
`~/.gemini/config/projects/default-cli-project.json` was removed.

## `/config`

A full-height page under the still-empty box, titled `Settings`, with a `Search:` field and
27 rows. Footer: `Keyboard: ↑/↓ Navigate  ←/→ Change  enter Select  esc Clear Search/Exit`.
Rows observed, top to bottom:

| Row | Value found |
|---|---|
| Agent Mode | request review |
| Agent View on Start | off |
| Animation Speed | medium |
| Artifact Review | asks for review |
| Billing Plan | Antigravity Starter Quota › |
| Color Scheme | terminal |
| Conversation Picker Grouping | none |
| Copy on Select | on |
| Editor | auto ($EDITOR) |
| Editor Mode | default |
| Enable Telemetry | off |
| Non-Workspace Access | off |
| Notifications | off |
| Queued Messages | Queue |
| Rendering Mode | native terminal (inline) |
| Seasonal Themes | off |
| Shared Server | off |
| Show Active Tasks | on |
| Show Feedback Survey | on |
| Show Headless Sessions | on |
| Show Tips | on |
| Terminal Title | off |
| Tool Permission | request-review |
| Usage Indicators | Context window |
| Use AI Credits | off |
| Verbosity | medium |
| Voice | auto · default › |

The two permission rows, and what changing each changed:

- **Agent Mode** cycles `request review` → `accept-edits` → `plan` → `request review` with
  ←/→. Each press wrote the new value immediately to `agentMode` in
  `~/.gemini/antigravity-cli/settings.json`; on `request review` the key was removed. The
  status row at the bottom changed at once to `accept-edits · Gemini Helium · high`.
  On this computer `auto` is unavailable: the page prints
  `Warning: 'auto' mode unavailable: AppArmor restricts unprivileged user namespaces` and
  never appears in the cycle. The row's hint: `'request review': standard behavior.
  'accept-edits': auto-approve file edits, prompt for commands. 'plan': research and plan
  without making changes`.
- **Tool Permission** cycles `request-review` → `always-proceed` → `strict` →
  `request-review` with ←/→. Each press wrote `toolPermission` to
  `~/.gemini/antigravity-cli/settings.json` immediately; on `request-review` the key was
  removed. Its hint: `Controls whether terminal commands require your approval before
  running.`

The other 25 rows are not permission rows and were not changed.

## `/permissions`

`/permissions` opens the **Permission Config Editor**, a page under the box, with three
scope rows and the hint below them:

```
Permission Config Editor
Select a config scope to edit:
> Project
  Shared with Antigravity
  Global
  Rules that apply only to this project (highest priority)
Keyboard: ↑/↓ Navigate  enter Save  esc Close
```

Enter opens the chosen scope as `Permissions — <scope>` with three views across the top:
`allowlist`, `denylist`, `asklist` (`←/→ to switch`). Empty views say `No allowlist rules.`
(or the matching list). Footer: `Keyboard: ↑/↓ Navigate  ←/→ Switch View  a Add rule  e Edit
rule  d/⌫ Delete rule  esc Close`. `a` opens `Add Rule — <scope> — <view>` with
`Enter a permission rule:` and `Format: action(target)`; `command(ls)` was accepted and
returned to the list with the rule shown and its count increased. Esc returns to the scope
menu; Esc again closes the page.

Each scope writes to a different one of Antigravity's own files, immediately, with no save
key pressed:

| Scope | File written | Where the rule landed |
|---|---|---|
| Project | `~/.gemini/config/projects/default-cli-project.json` (created) | `permissionGrants.permissionGrants.allow: ["command(ls)"]` |
| Shared with Antigravity | `~/.gemini/config/config.json` | `userSettings.globalPermissionGrants.allow: ["command(pwd)"]` |
| Global | `~/.gemini/antigravity-cli/settings.json` | `permissions.allow: ["command(whoami)"]` |

In the Global scope the other two views wrote the same way: `denylist` added
`command(rm)` to `permissions.deny`, and `asklist` added `command(sudo)` to
`permissions.ask`. Adding the Project rule created no file in the throwaway project folder.

## Not measured

- A model turn after any change: no message was sent, so what a tool call does under a
  changed Agent Mode, Tool Permission or rule list is not in this record.
- Editing or deleting an existing rule: the pages show `e Edit rule` and `d/⌫ Delete rule`,
  which were not pressed.
- A row on `/config` other than Agent Mode and Tool Permission.
- The `auto` Agent Mode: unavailable on this computer (AppArmor warning above).
- Whether Antigravity's own app reads the Shared with Antigravity list the same way its CLI
  does: only the file write was seen.
