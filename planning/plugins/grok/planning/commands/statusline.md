---
description: Wire, check, or remove the plan-execution progress bar in Grok's status row. Triggers on "install the progress bar", "wire the plan statusline", "is the progress bar set up", "remove the statusline bar".
argument-hint: "[install|status|remove] [--force]"
---

# /planning:statusline

Grok draws one status row under its prompt from `[ui.status_line]` in its own
`config.toml`. A plugin cannot set that row, so this command writes it for you. The bar
ships with this plugin: `skills/executing-plans/scripts/statusline-chain.sh` runs your own
row first, then `plan-progress.py` draws the bar on the next line. The same row also keeps
the session's context reading, which the plan gate's context check reads
(`skills/executing-plans/references/session-handoff.md`).

Wiring is **global and one-time**: it applies in every project. The bar prints nothing when
no plan is executing.

## Run

The user invoked this with: `$ARGUMENTS`

Map the argument to a subcommand and run it with `run_terminal_command`:

| Argument | Command |
|---|---|
| `install` (or empty) | `python3 "${GROK_PLUGIN_ROOT}/skills/executing-plans/scripts/statusline-install-grok.py" --install` |
| `status` | `python3 "${GROK_PLUGIN_ROOT}/skills/executing-plans/scripts/statusline-install-grok.py" --status` |
| `remove` | `python3 "${GROK_PLUGIN_ROOT}/skills/executing-plans/scripts/statusline-install-grok.py" --remove` |

Append `--force` when the user passed it. If `${GROK_PLUGIN_ROOT}` reads literally here,
use the absolute path of this plugin's installed folder: the folder that holds this file's
`commands/` folder and `.grok-plugin/`.

The script edits `$GROK_HOME/config.toml` (else `~/.grok/config.toml`), and only the
`[ui.status_line]` table in it. The row it writes runs the newest copy of this plugin that
`grok plugin install` put under `installed-plugins/`, so an update needs no re-run.

Report the script's own output. These cases need a word of explanation:

- **A row already running the bar**, for example one wired from the Claude Code copy of this
  plugin, is repaired in place: it now runs this install's copy, and a base it kept stays
  kept. There is still one row.
- **Another command row** is kept as the base: it runs first and the bar is drawn under it.
  `remove` puts it back.
- **A `builtin` row** is refused, because a command row would replace it. Say so, and ask the
  user before re-running with `--force`. Do not pass `--force` on your own initiative.
- **A command row that already runs `plan-progress.py`** is refused too: chaining it would
  draw the bar twice. Ask before `--force`.
- **A file that is not valid TOML** is refused, and nothing is changed. Say which file, and
  let the user look; do not offer to rewrite it.
- **After a successful install**, tell the user to restart Grok, which reads the row at
  startup. The bar shows only while a plan is executing, so an empty row then is expected.
