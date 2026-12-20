# Acceptance: the screen check on macOS, beside a Keychain watch (2026-12-20)

Backlog-sweep Sub-plan 4, Task 4.4, closing BL-150. One run on the macOS drill host over SSH
(master OD-22): no service started, no bot token used. This page names processes, operations and
keychain files only; no item, account or secret was printed or kept.

Result: Keychain read by Claude Code 2.1.205

The platform guard stays: the check does not run on macOS (`TmuxScreenChecker`,
`tests/live/test_screen_check_live.py`).

## What ran

- **Host:** macOS 27.2.1 on Apple Silicon (arm64), drill host `192.168.0.149`, reached through a
  login shell (`/opt/homebrew/bin` and `~/.local/bin` on `PATH`), tmux 3.8, uv 0.12.5.
- **Agents:**
  - Claude Code 2.1.205 (`/opt/homebrew/bin/claude`);
  - Codex 0.165.0 (`codex-cli 0.165.0`, `/opt/homebrew/bin/codex`);
  - `cursor-agent` 2026.10.22-27dcf5f (legacy Cursor). Its `--version` stopped at "Your macOS
    login keychain is locked", so the pass leaves it out, as any agent whose version cannot be
    read; it is never started by the check.
  - OpenCode and Grok Build are not installed there.
- **Code:** this branch at `2819d3f1`, copied with `git archive` into a `mktemp -d` folder on the
  host, with the platform guard lifted in that copy only (the checker's `platform` test, and the
  live test's two skips). Removed afterwards.
- **Watch:** `/usr/bin/log stream --style compact --predicate 'subsystem == "com.apple.securityd"'`
  beside `tests/live/test_screen_check_live.py`, one test at a time between timed marks; then
  the same at `--level debug` (trustd left out). `log` alone is zsh's own builtin there.
- **Control:** `security find-generic-password -s <a name that does not exist>`. At the default
  level it logs only a session and database open; at debug it logs the keychain it opens ("we
  think the login keychain is …/login.keychain", "switching to keychain-db"). So only the debug
  watch can tell a lookup from the Security framework merely starting.

## What the watch showed

| Agent | Check | Keychain files the agent opened | Item queries to `secd` |
|---|---|---|---|
| Codex 0.165.0 | PASS (first run) | the throwaway home's `Library/Keychains/login.keychain` (absent), then `/Library/Keychains/System.keychain` | none |
| Claude Code 2.1.205 | PASS (twice) | the same, for Claude and for each `security` it starts (two per start) | one `copy_matching` per start |

- **The throwaway home hides the login keychain file.** Every lookup that resolves "the login
  keychain" resolves it under `$HOME`, so under the check's throwaway home, where there is none;
  it then falls back to the System keychain, which holds certificate anchors, no logins. No line
  from any agent, or from a `security` it started, named the owner's `~/Library/Keychains`.
- **It does not hide the data-protection keychain.** Claude logs `xpc: not using system keychain`
  and sends `copy_matching` to `secd` (`2.1.205[89123]`, `2.1.205[89192]`: one per start, the
  idle start and the shell start). That keychain is the user's, whatever `$HOME` says. Its answer
  is not logged; the query alone means the check cannot promise Claude reads no login on macOS.
- **Codex sent no item query.** Its Security calls were TLS trust evaluation; `secd`'s other
  `copy_matching` lines in the window came from `sharingd`, a system daemon.
- **The `--version` probes touch no keychain:** `claude --version` and `codex --version` alone
  logged nothing from either agent.
- Over SSH the login keychain is locked ("User interaction is not allowed"). Under the owner's
  logged-in session, where the service runs, it is not; that is why a query is enough to keep
  the guard.

## Found on the way, fixed

- **Codex's update dialog read as a changed screen.** Codex 0.165 is outdated (0.179 is current).
  Its first start fetched the latest version into the throwaway home; its second start
  (`shell-start`) then opened on "Update available · 0.165.0 → 0.179.0", and the check read FAIL
  three times in a row after the first PASS. With `check_for_update_on_startup = false` in the
  recipe's `config.toml` it passed three times in a row there, and on this Linux host with Codex
  0.179 (`tests/live/test_screen_check_live.py`: 4 passed). Claude 2.1.205, far older than this
  host's, showed no such dialog. OpenCode and Grok could not be run outdated; a dialog of theirs
  would read FAIL at a named step with its screens kept, never PASS.
- **The live test's alias case raised `KeyError`** when `cursor-agent` printed no version. It now
  skips as BLOCKED, as the other cases do.

## What would change the answer

A Claude Code that stops querying the data-protection keychain at start, or a way to start it
with that query answered by nothing of the owner's. Re-measure with the same debug watch: the
lines to look for are `copy_matching` from the agent's own process, and any keychain path
outside the throwaway home.
