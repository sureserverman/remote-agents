# Plan demo — 2026-12-18-pluggable-frontends-and-agents-sub-02-backend-contract-plan

Environment: (see below)

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

# Stage 3

## Outcome 1
> Works: each limits row and the Claude Remote Control row shows the same title, value and labels as in v0.84.2, and a press changes it as before
Verdict: holds
Evidence: (console half; the bot's half is not shown here: it needs the owner's phone and bot token on the upgraded service)
Setup, same for every run: a throwaway HOME made by `/tmp/claude-1000/s/761612581327/scratchpad/demo3/mkhome.sh` (config.toml with [paths] dev_root/registry_path/database_path and a [limits] table, plus a one-project registry, the shape `_throwaway_home` builds). Each build ran on its own socket, with the server started under that HOME:
`env -u TMUX HOME=<home> tmux -L remote-agents-demo-<name> new-session -d -s tui -x 150 -y 50 'env -u TMUX HOME=<home> <program> tui'`.
`show-environment -g HOME` printed the throwaway HOME each time. <program> was `.venv/bin/python3 -m remote_agents` at 4b7493e2 ("new") or `/home/user/.local/bin/remote-agents` v0.84.2 ("old"). `,` opened Settings. Before each Enter, the target row was confirmed bold in `capture-pane -e`.
Run 1 (new1/old1, no ~/.claude). Both Settings screens drew the same rows with the same values:
  `Claude Remote Control · Claude's default`, `Claude limits source · status line`, `OpenCode limits · off`, `Cursor limits · off`.
  The one difference: the new build lists OpenCode limits above Cursor limits; v0.84.2 lists Cursor limits first.
Run 2 (new2/old2, with `~/.claude.json` = {} and `~/.claude/settings.json` = {}). Each press gave the same row text, toast and file contents on both builds:
  - Claude Remote Control, press 1: row `· on`; settings.json `{"remoteControlAtStartup": true}`.
  - Press 2: toast "Claude Remote Control is now off."; row `· off`; `false` in the file.
  - Press 3: toast "Claude Remote Control is now Claude's default."; row `· Claude's default`; file back to `{}`.
  - Claude limits source, press 1: toast "Claude limits source is now usage API (reads your Claude credential, calls Anthropic)."; row `· usage API (reads your Claude credential, calls Anthropic)`; config.toml `claude_limits_source = "usage-api"`.
  - Press 2: row `· status line`; `"status-line"` in the file. Press 3: back to usage API.
  - Cursor limits, Yes: toast "Cursor limits is now on (reads your Cursor login, calls Cursor)."; row `· on (reads your Cursor login, calls Cursor)`; `cursor_limits_source = "usage-api"`.
  - Next press: "Cursor limits is now off."; `"off"` in the file.
  - OpenCode limits, Yes: toast "OpenCode limits is now on (unqualified: no measured sample; limits stay withheld)."; row has the same label; `opencode_limits_source = "usage-api"`.
  - Next press: "OpenCode limits is now off."; `"off"` in the file.
Run 7 (new7/old7) checked that stored values are read back. Each config was preset with all three sources = "usage-api" and settings.json `remoteControlAtStartup: false`. Both builds then drew `Claude Remote Control · off` and `Claude limits source · usage API (...)`. Both also drew `Cursor limits · on (reads your Cursor login, calls Cursor)` and `OpenCode limits · on (unqualified: ...)`. Same text; only the Cursor/OpenCode order differs.


## Outcome 2
> Works: turning on a Cursor or OpenCode limits read still asks the same question first
Verdict: holds
Evidence: (console half; the bot is not shown here)
Run 2 (new2/old2). Enter on `Cursor limits · off` opened the same modal on both builds, word for word:
  "Turn on Cursor limits?" / "This service will read the login token the Cursor CLI keeps on this machine and send it to Cursor's server to ask for your usage, at most once a minute from each surface. It never changes or refreshes that token. Once that login is unusable, it runs `cursor-agent --version`, and if that is Grok, `cursor-agent usage --json`, which uses and may renew Grok's own login. Nothing is read or sent while this is off."
  Options: "Cancel" (bold, highlighted by default) and "Yes, turn on Cursor limits".
Enter on Cancel: the row stayed `· off`, and `grep -c cursor config.toml` printed 0 on both builds. Re-opening, pressing Down (bold moved to "Yes, ...") and Enter turned it on (see Outcome 1).
Enter on `OpenCode limits · off` opened the same modal on both builds:
  "Turn on OpenCode limits?" / "The OpenCode metered shape has no authorized measured sample yet, so readings remain unqualified and are withheld from normal decisions. Once qualified, this service would ask the running OpenCode shared service for your OpenCode Go allowance and Console budgets, at most once a minute from each surface. ... This service never reads or copies that login, never starts the shared service, and changes no OpenCode setting. Nothing is read or sent while this is off."
  Options: "Cancel" (default) and "Yes, turn on OpenCode limits".
Cancel left the row `· off` with no opencode key written. Yes turned it on. Turning either one off asked nothing, on both builds.
The question came back before every turn-on, in runs 4, 5 and 6 too.


## Outcome 3
> Works on the bot: a Settings message sent before the upgrade still answers its buttons
Verdict: not shown here
Evidence: needs: the owner's phone on the upgraded service


## Outcome 4
> A press whose write the config file refuses → the row shows the unchanged value, as it does today
Verdict: holds
Evidence: (console half; the bot is not shown here)
A read-only config.toml alone does NOT make the write fail on either build.
  - Run 4 (new4/old4): config.toml chmod 0444 before start. Every press still wrote the file, on both builds. The sha256 changed, the mode stayed -r--r--r--, and the three `*_limits_source = "usage-api"` lines appeared.
  - Run 5 (new5/old5): the config dir was also chmod 0555 before start. Both builds reset the dir to drwx------ at startup, and the writes again succeeded on both.
Run 6 (new6/old6) made a real refusal. Both builds started normally, Settings opened, and only then were config.toml set to 0444 and ~/.config/remote-agents to 0555 (`ls -ld` confirmed dr-xr-xr-x / -r--r--r--). Then, on both builds:
  - Claude limits source: row stayed `· status line`; toast "Claude limits source could not be changed; it is still status line."
  - Cursor limits: same question, Yes. Row stayed `· off`; toast "Cursor limits could not be changed; it is still off."
  - OpenCode limits: same question, Yes. Row stayed `· off`; toast "OpenCode limits could not be changed; it is still off."
  - The config.toml sha256 did not change (new 0e7c6a3b..., old 01797bd7...). Neither app crashed.
  - After restoring the dir to 0700 and the file to 0600, one more press on Claude limits source worked on both builds (`· usage API (...)`, `claude_limits_source = "usage-api"`).
The Claude Remote Control row writes Claude's own settings file. A refused write there behaves the same on both builds:
  - Run 1: no ~/.claude. Toast "Claude Remote Control could not be changed; it is still Claude's default."; row unchanged.
  - Run 5: ~/.claude 0555, settings.json 0444. Same toast and row; settings.json sha256 unchanged (ca3d163b...).

## Findings

- Minor: on the console's Settings, "OpenCode limits" now sits above "Cursor limits". v0.84.2 shows Cursor first. This was already disclosed (registry order). Titles, values, labels, questions and toasts are otherwise the same, word for word.
- Note, not a regression (same on v0.84.2): a read-only (0444) config.toml does not stop a Settings write. Both builds replace the file and keep its mode. Both also reset ~/.config/remote-agents to 0700 at startup. A refusal is only possible if the dir is made read-only after startup.
- Note, same on both builds: OpenCode Remote Control showed "unavailable" in run 1 and "port held by another process · local only" in later runs. This row is not one this stage changed.
- Blocking: none. Material: none.

Cleanup: every private server was ended with `tmux -L remote-agents-demo-<name> kill-session -t tui` (new1-2, new4-7, old1-2, old4-7). A scan of /proc found no process left running with a demo HOME. No background jobs were left running. Helper scripts are in /tmp/claude-1000/s/761612581327/scratchpad/demo3/.
